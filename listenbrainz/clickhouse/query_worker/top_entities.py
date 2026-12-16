"""Rank per-user entities across calendar ranges using the live daily counts."""
from datetime import datetime, time, timedelta
from itertools import groupby
from operator import itemgetter

from more_itertools import chunked

from data.stats_range import dates_for_stats_range
from listenbrainz.clickhouse.ingestion.stats import STORED_COUNTS
from listenbrainz.clickhouse.query_worker.stats import USERS_PER_QUERY, StatsRange, refresh_stats


def refresh_top_entities(stat, stats_ranges, counts, rows, incremental):
    def prepare_ranges(client, as_of):
        tomorrow = datetime.combine(as_of.date() + timedelta(days=1), time.min, as_of.tzinfo)

        def users_with_counts(start, end_day):
            # The stored rows, without merging their versions: a user whose latest count is zero only
            # costs a query that returns nothing for them.
            users = client.query(f"""
                SELECT DISTINCT user_id FROM {STORED_COUNTS[counts.name]}
                 WHERE day >= {{start:Date}} AND day < {{end:Date}} AND listen_count > 0 ORDER BY user_id
            """, parameters={"start": start.date(), "end": end_day}).result_rows
            return [user_id for (user_id,) in users]

        def plan(stats_range):
            start, end = dates_for_stats_range(stats_range, as_of)
            if stats_range == "all_time":
                end = tomorrow
            query_end = min(end, tomorrow)

            def range_rows(users):
                if users is None:
                    users = users_with_counts(start, query_end.date())
                return rows(client, users, start, query_end)

            return StatsRange(start, end, query_end.date(), range_rows)

        return plan

    yield from refresh_stats(stat, stats_ranges, counts, prepare_ranges, incremental)


def ranked_entities(client, counts, users, start, end, entity_id, fields, tie_breakers, labels):
    query = f"""
        WITH counts AS (
            SELECT user_id, {entity_id}, sum(listen_count) AS listens
              FROM {{{counts.name}:Identifier}}
             WHERE user_id IN {{users:Array(UInt32)}}
               AND day >= {{start:Date}} AND day < {{end:Date}}
             GROUP BY user_id, {entity_id}
            HAVING listens > 0
        ), ranked AS (
            SELECT *, rank() OVER (PARTITION BY user_id ORDER BY listens DESC) AS position,
                   count() OVER (PARTITION BY user_id) AS total
              FROM counts
        )
        SELECT user_id, listens, total, {fields}
          FROM (SELECT * FROM ranked WHERE position <= 1000) AS top_entities
          ANY LEFT JOIN ({labels}) AS labels USING ({entity_id})
         ORDER BY user_id, listens DESC, {tie_breakers}
         LIMIT 1000 BY user_id
    """
    for batch in chunked(users, USERS_PER_QUERY):
        params = {"start": start.date(), "end": end.date(), "users": batch}
        with client.query_rows_stream(query, parameters=params, query_formats={"UUID": "string"}) as rows:
            yield from groupby(rows, itemgetter(0))
