"""User daily activity from a reusable UTC hourly aggregate."""
import calendar
from datetime import datetime, time, timedelta, timezone

from data.stats_range import dates_for_stats_range
from listenbrainz.clickhouse.query_worker.stats import StatsRange, refresh_activity


def daily_activity_rows(client, start_day, end_day, users=None):
    user_filter = "AND user_id IN {users:Array(UInt32)}" if users is not None else ""
    query = f"""
        SELECT user_id, groupArray((weekday, hour, total))
          FROM (
                SELECT user_id, toDayOfWeek(day) AS weekday, hour,
                       sum(listen_count) AS total
                  FROM {{hourly_listen_counts:Identifier}}
                 WHERE day >= {{start:Date}} AND day < {{end:Date}} {user_filter}
                 GROUP BY user_id, weekday, hour
                HAVING total > 0
          )
      GROUP BY user_id
    """
    parameters = {"start": start_day, "end": end_day, "users": users}
    with client.query_rows_stream(query, parameters=parameters) as rows:
        for user_id, cells in rows:
            yield {
                "user_id": user_id,
                "data": [
                    {"day": calendar.day_name[weekday - 1], "hour": hour, "listen_count": count}
                    for weekday, hour, count in sorted(cells)
                ],
            }


def activity_window(stats_range, as_of):
    """The (start, end, exclusive end day) of a range, with all-time ending today."""
    start, end = dates_for_stats_range(stats_range, as_of)
    if stats_range == "all_time":
        end = datetime.combine(as_of.date(), time.max, timezone.utc)
    tomorrow = as_of.date() + timedelta(days=1)
    end_day = tomorrow if stats_range == "all_time" else min(end.date(), tomorrow)
    return start, end, end_day


def _daily_activity_range(client, stats_range, as_of):
    start, end, end_day = activity_window(stats_range, as_of)
    return StatsRange(start, end, end_day, lambda users: daily_activity_rows(client, start.date(), end_day, users))


def daily_activity(stats_ranges=None, incremental=False):
    yield from refresh_activity("daily_activity", stats_ranges, _daily_activity_range, incremental)
