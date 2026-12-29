"""Update one table of per-user contributions at a time."""

from contextlib import ExitStack, contextmanager

from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.popularity_queries import artists, recordings, release_groups


# Each query counts the staged input, either additions or the user's complete history.
COUNT_QUERIES = {
    ("artist",): artists.USER_COUNTS,
    ("recording",): recordings.USER_COUNTS,
    ("release_group",): release_groups.USER_COUNTS,
    ("artist", "recording"): recordings.USER_ARTIST_COUNTS,
    ("artist", "release_group"): release_groups.USER_ARTIST_COUNTS,
}


def _changes(keys, table):
    """Add new plays to saved counts. A recount replaces every key, including those that disappeared."""
    return f"""
        ENGINE = MergeTree ORDER BY ({keys}) AS
        SELECT {keys}, sum(previous) AS previous, sum(current) AS current
          FROM (
              SELECT {keys}, toInt64(0) AS previous, listen_count AS current
                FROM popularity_new_counts
              UNION ALL
              SELECT {keys}, listen_count, if(user_id IN popularity_recount_users, 0, listen_count)
                FROM {table} FINAL
               WHERE user_id IN popularity_recount_users OR ({keys}) IN (
                   SELECT {keys} FROM popularity_new_counts WHERE user_id NOT IN popularity_recount_users
               )
          ) GROUP BY {keys}
         HAVING previous != current
    """


@contextmanager
def update_counts(client, fields, epoch, incremental):
    """Write the new counts and keep this table's changes available while its totals are read."""
    table = "popularity_user_" + "_".join(fields)
    keys = "user_id, " + ", ".join(f"{field}_id" for field in fields)
    query = COUNT_QUERIES[fields]
    with ExitStack() as output:
        if incremental:
            # The comparison reads the new counts twice, once to look up previous contributions.
            definition = f"ENGINE = MergeTree ORDER BY ({keys}) AS {query}"
            with temporary_table(client, "popularity_new_counts", definition):
                output.enter_context(temporary_table(client, "popularity_changes", _changes(keys, table)))
            query = f"SELECT {keys}, current AS listen_count FROM popularity_changes"
        else:
            client.command(f"TRUNCATE TABLE {table} SETTINGS max_table_size_to_drop = 0")

        # A zero count deletes the previous version from subsequent FINAL reads.
        client.command(f"""
            INSERT INTO {table}
            SELECT {keys}, listen_count, {{epoch:UInt64}}, listen_count = 0 FROM ({query})
        """, parameters={"epoch": epoch}, settings={"async_insert": 0})
        yield table
