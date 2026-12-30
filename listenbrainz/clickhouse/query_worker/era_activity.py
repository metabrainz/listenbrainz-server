"""Per-user listens by the first release year of their release groups, from the live daily counts."""
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_RELEASE_GROUP_COUNTS
from listenbrainz.clickhouse.query_worker.top_entities import query_entity_batches, refresh_top_entities


# As in Spark, listens to releases without a matched release group or a plausible year are left out.
FIRST_YEAR = 1800

# A matched release group's ID holds its MBID. The counts leave out listens to a matched release group without
# a title, which Spark would count. MusicBrainz requires release group titles.
MATCHED_COUNTS = f"""
    SELECT user_id, release_group_id.2 AS release_group_mbid, sum(listen_count) AS listens
      FROM {{{DAILY_RELEASE_GROUP_COUNTS.name}:Identifier}}
     WHERE user_id IN {{users:Array(UInt32)}} AND day >= {{start:Date}} AND day < {{end:Date}}
       AND release_group_id.1
     GROUP BY user_id, release_group_mbid
    HAVING listens > 0
"""

# The year lookup reads only the batch's release groups, so that the join does not hash the whole cache.
YEARS = f"""
    SELECT user_id, year, sum(listens) AS listen_count
      FROM entity_counts
     INNER JOIN (
        SELECT release_group_mbid, assumeNotNull(first_release_date_year) AS year
          FROM release_group_metadata_cache
         WHERE first_release_date_year >= {FIRST_YEAR}
           AND release_group_mbid IN (SELECT release_group_mbid FROM entity_counts)
     ) AS years USING (release_group_mbid)
     GROUP BY user_id, year
     ORDER BY user_id, year
"""


def _era_activity_rows(client, users, start, end, stats_range):
    for user_id, records in query_entity_batches(client, users, start, end, MATCHED_COUNTS, YEARS):
        # As in Spark, a user without a listen of a known year has no era activity. During an incremental
        # refresh, the missing row clears earlier activity.
        yield {"user_id": user_id, "data": [{"year": year, "listen_count": listens}
                                            for _, year, listens in records]}


def era_activity(stats_ranges=None, incremental=False):
    # The years come from the metadata cache, which an extended publication would never reread for users
    # without new listens. A release group's first release year moves whenever an earlier release is added.
    # all_time, whose to_ts moves each day, is therefore rebuilt daily. The other ranges pick up year changes
    # when their period next starts.
    # TODO: Even a full refresh only rereads years for the release groups in the daily counts.
    # Listens counted before their release was cached stay unmatched. Release groups that MusicBrainz
    # has since merged away have no cached year. In both cases, era activity omits the listens until
    # ingestion recounts that user's day (see ingestion.stats).
    yield from refresh_top_entities("era_activity", stats_ranges, DAILY_RELEASE_GROUP_COUNTS, _era_activity_rows,
                                    incremental, extendable=False)
