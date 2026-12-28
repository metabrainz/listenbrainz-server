"""Rank per-user entities across calendar ranges using the live daily counts."""
from datetime import datetime, time, timedelta
from itertools import groupby
from operator import itemgetter

from more_itertools import chunked

from data.stats_range import dates_for_stats_range
from listenbrainz.clickhouse.ingestion.stats import STORED_COUNTS
from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.stats import USERS_PER_QUERY, StatsRange, refresh_stats


ENTITY_LIMIT = 1000


def entity_range(stats_range, as_of):
    """Return the reported boundaries and the exclusive end of the days to count."""
    tomorrow = datetime.combine(as_of.date() + timedelta(days=1), time.min, as_of.tzinfo)
    start, end = dates_for_stats_range(stats_range, as_of)
    if stats_range == "all_time":
        end = tomorrow
    return start, end, min(end, tomorrow)


def refresh_top_entities(stat, stats_ranges, counts, rows, incremental, extendable=True):
    def prepare_ranges(client, as_of):
        def users_with_counts(start, end_day):
            # The stored rows, without merging their versions: a user whose latest count is zero only
            # costs a query that returns nothing for them.
            users = client.query(f"""
                SELECT DISTINCT user_id FROM {STORED_COUNTS[counts.name]}
                 WHERE day >= {{start:Date}} AND day < {{end:Date}} AND listen_count > 0 ORDER BY user_id
            """, parameters={"start": start.date(), "end": end_day}).result_rows
            return [user_id for (user_id,) in users]

        def plan(stats_range):
            start, end, query_end = entity_range(stats_range, as_of)

            def range_rows(users):
                if users is None:
                    users = users_with_counts(start, query_end.date())
                return rows(client, users, start, query_end, stats_range)

            return StatsRange(start, end, query_end.date(), range_rows, extendable)

        return plan

    yield from refresh_stats(stat, stats_ranges, counts, prepare_ranges, incremental)


def summed_counts(counts, keys):
    """Sum a batch's daily counts over the requested range."""
    return f"""
        SELECT user_id, {keys}, sum(listen_count) AS listens
          FROM {{{counts.name}:Identifier}}
         WHERE user_id IN {{users:Array(UInt32)}} AND day >= {{start:Date}} AND day < {{end:Date}}
         GROUP BY user_id, {keys}
        HAVING listens > 0
    """


def query_entity_batches(client, users, start, end, counts_query, rows_query):
    # Both the label lookup and the ranking read entity_counts. ClickHouse would execute a
    # WITH query twice, so materialize these counts once per batch.
    for batch in chunked(users, USERS_PER_QUERY):
        params = {"users": batch, "start": start.date(), "end": end.date()}
        with temporary_table(client, "entity_counts", f"ENGINE = Memory AS {counts_query}", params), \
                client.query_rows_stream(rows_query, query_formats={"UUID": "string"}) as rows:
            yield from groupby(rows, itemgetter(0))


def ranked_entities(client, counts, users, start, end, entity_id, fields, tie_breakers, labels,
                    limit=ENTITY_LIMIT):
    # Artists and release groups can be ranked before looking up labels. Keep ties at the
    # cutoff until the labels are available to break them.
    candidates = f"""
        SELECT *, count() OVER (PARTITION BY user_id) AS total
          FROM ({summed_counts(counts, entity_id)})
       QUALIFY rank() OVER (PARTITION BY user_id ORDER BY listens DESC) <= {limit}
    """
    query = f"""
        SELECT user_id, listens, total, {fields}
          FROM entity_counts
          ANY LEFT JOIN ({labels}) AS labels USING ({entity_id})
         ORDER BY user_id, listens DESC, {tie_breakers}
         LIMIT {limit} BY user_id
    """
    yield from query_entity_batches(client, users, start, end, candidates, query)
