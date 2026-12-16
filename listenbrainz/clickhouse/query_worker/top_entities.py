"""Rank per-user entities across calendar ranges using daily signed counts."""
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from functools import cache
from itertools import groupby
from operator import itemgetter

from more_itertools import chunked

from data.stats_range import dates_for_stats_range
from listenbrainz.clickhouse.query_worker.stats import USERS_PER_QUERY, StatsRange, refresh_stats


def refresh_top_entities(stat, stats_ranges, counts, rows, incremental, metadata=nullcontext):
    def prepare_ranges(client, as_of):
        tomorrow = datetime.combine(as_of.date() + timedelta(days=1), time.min, as_of.tzinfo)

        @cache
        def all_users():
            users = client.query(f"SELECT DISTINCT user_id FROM {{{counts.name}:Identifier}} ORDER BY user_id").result_rows
            return [user_id for (user_id,) in users]

        def plan(stats_range):
            start, end = dates_for_stats_range(stats_range, as_of)
            if stats_range == "all_time":
                end = tomorrow
            query_end = min(end, tomorrow)

            def range_rows(users):
                return rows(client, all_users() if users is None else users, start, query_end)

            return StatsRange(start, end, query_end.date(), range_rows)

        return plan

    yield from refresh_stats(stat, stats_ranges, counts, prepare_ranges, incremental, metadata=metadata)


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
