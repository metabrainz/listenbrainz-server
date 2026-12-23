"""Prepare the ClickHouse tables shared by all five popularity outputs."""

import logging
from contextlib import ExitStack, contextmanager

from listenbrainz.clickhouse.ingestion.storage import EFFECTIVE_ROWS, NO_CUTOFF
from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.popularity_queries import artists, contributions, mappings, release_groups
from listenbrainz.clickhouse.query_worker.popularity_queries.totals import totals_query


logger = logging.getLogger(__name__)

CHANGED_DAYS = """
    ENGINE = MergeTree ORDER BY (user_id, day) AS
    SELECT user_id, day, max(force_recount) OR min(earliest_created_us) <= {previous:Int64} AS recount
      FROM user_listen_ingestions_live
     WHERE epoch >= {after:UInt64} AND epoch < {through:UInt64}
     GROUP BY user_id, day
"""

# Creation time is part of a listen's identity. Only strictly newer events are guaranteed
# to be additions. A single deletion, tie or possible replay makes us recount the entire user.
RECOUNT_USERS = f"""
    ENGINE = MergeTree ORDER BY user_id AS
    SELECT user_id FROM popularity_changed_days WHERE recount
    UNION DISTINCT
    {release_groups.RECOUNT_USERS}
"""

# Use the stored (user_id, day) sorting key while applying the same filters as effective_listens.
SOURCE = f"""
    ENGINE = MergeTree ORDER BY user_id AS
    SELECT user_id, toUnixTimestamp64Micro(created) AS created_us, recording_mbid, release_mbid, artist_credit_mbids
    {EFFECTIVE_ROWS}
       AND day >= toDate('2002-01-01')
"""

INCREMENTAL_SOURCE = SOURCE + """
       AND (user_id IN popularity_recount_users
            OR (created_us > {previous:Int64}
                AND (user_id, day) IN (SELECT user_id, day FROM popularity_changed_days)))
"""

INTEGER_LISTENS = """
    ENGINE = MergeTree ORDER BY user_id AS
    SELECT user_id, recording_id, release_group_id,
           arrayMap(mbid -> joinGet('popularity_artist_lookup', 'artist_id', mbid), artist_credit_mbids) AS artist_ids
      FROM popularity_source
      ANY LEFT JOIN (
          SELECT recording_mbid, toNullable(recording_id) AS recording_id FROM popularity_recording_keys
      ) AS recordings USING (recording_mbid)
      ANY LEFT JOIN (
          SELECT release_mbid, toNullable(release_group_id) AS release_group_id FROM popularity_group_membership
      ) AS releases USING (release_mbid)
"""


@contextmanager
def popularity_snapshot(client, previous_epoch=None, epoch=None, previous_max_created_us=None):
    """Keep the same listens and ID mappings for all five outputs."""
    incremental = previous_epoch is not None
    if incremental and previous_max_created_us is None:
        raise ValueError("Incremental popularity requires the previous creation-time checkpoint")
    if not incremental:
        previous_max_created_us = NO_CUTOFF
    with ExitStack() as run:
        parameters = None
        if incremental:
            parameters = {"previous": previous_max_created_us}
            window = {**parameters, "after": previous_epoch, "through": epoch}
            run.enter_context(temporary_table(client, "popularity_changed_days", CHANGED_DAYS, window))
            run.enter_context(temporary_table(client, "popularity_recount_users", RECOUNT_USERS))

        # Release the MBID copy and the in-memory artist lookup once we have the integer listens.
        source = INCREMENTAL_SOURCE if incremental else SOURCE
        with temporary_table(client, "popularity_source", source, parameters):
            # A concurrent delivery can land after staging. Only advance to a timestamp we actually read.
            listens, newest = client.query("SELECT count(), maxOrNull(created_us) FROM popularity_source").first_row
            max_created_us = previous_max_created_us if newest is None else max(previous_max_created_us, newest)
            if incremental:
                users, recounts = client.query("""
                    SELECT uniqExactIf(user_id, user_id NOT IN popularity_recount_users),
                           (SELECT count() FROM popularity_recount_users)
                      FROM popularity_changed_days
                """).first_row
                logger.info("Staged %d listens for popularity, %d users with additions and %d recounts",
                            listens, users, recounts)
            run.enter_context(mappings.staged_mappings(client, incremental))
            with temporary_table(client, "popularity_artist_lookup", artists.ARTIST_LOOKUP):
                run.enter_context(temporary_table(client, "popularity_input", INTEGER_LISTENS))

        yield max_created_us


def update_popularity(client, epoch, incremental):
    """Update each table and yield its totals query. Read the results before advancing to the next table."""
    for fields in contributions.COUNT_QUERIES:
        name = fields[0] if len(fields) == 1 else f"top_{fields[1]}"
        with contributions.update_counts(client, fields, epoch, incremental) as table:
            yield name, totals_query(fields, f"{table} FINAL", incremental)
    mappings.save_mappings(client)
