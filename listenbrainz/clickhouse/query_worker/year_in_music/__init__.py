"""Refresh a calendar year's reports in a single ClickHouse job."""

from contextlib import ExitStack
from datetime import datetime, timezone
from functools import cached_property

from more_itertools import chunked

from listenbrainz.clickhouse import yim_messages as messages
from listenbrainz.clickhouse.query_worker.artist_map import artist_map_rows
from listenbrainz.clickhouse.query_worker.artists import artist_rows
from listenbrainz.clickhouse.query_worker.listens.aggregates import bulk_stats_client, recording_plays
from listenbrainz.clickhouse.query_worker.recordings import recording_rows
from listenbrainz.clickhouse.query_worker.release_groups import release_group_rows
from listenbrainz.clickhouse.query_worker.stats import BATCH_SIZE
from listenbrainz.clickhouse.query_worker.year_in_music import activity, metadata


class Year:
    """The UTC range and active users shared by the reports."""

    def __init__(self, client, year, tables, stats):
        self.stats = stats
        self.tables = tables
        self.client = client
        self.start = datetime(year, 1, 1, tzinfo=timezone.utc)
        self.end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        self.params = {"start": self.start.date(), "end": self.end.date(), "year": year, "first": messages.FIRST_YEAR}

    @cached_property
    def summary(self):
        # Break weekday ties in calendar order, starting with Monday.
        return list(self.rows("""
            SELECT user_id, sum(plays), argMin(weekday, (-plays, weekday))
              FROM (
                  SELECT user_id, toDayOfWeek(day) AS weekday, sum(listen_count) AS plays
                    FROM {hourly_listen_counts:Identifier}
                   WHERE day >= {start:Date} AND day < {end:Date}
                   GROUP BY user_id, weekday
              )
             GROUP BY user_id ORDER BY user_id
        """))

    @cached_property
    def users(self):
        if "total_listen_count" in self.stats or "day_of_week" in self.stats:
            return [user_id for user_id, _, _ in self.summary]
        return [user_id for user_id, in self.rows("""
            SELECT DISTINCT user_id FROM {hourly_listen_counts:Identifier}
             WHERE day >= {start:Date} AND day < {end:Date} ORDER BY user_id
        """)]

    @cached_property
    def plays(self):
        fields = "recording_mbid, release_mbid, artist_mbids"
        return self.tables.enter_context(recording_plays(self.client, self.params, fields))

    def rows(self, query):
        with self.client.query_rows_stream(query, parameters=self.params, query_formats={"UUID": "string"}) as rows:
            yield from rows


def ranking(rows):
    # Apply the limit in ClickHouse, before dropping invalid entries or grouping artists by country.
    return lambda window: rows(window.client, window.users, window.start, window.end, "year", limit=50)


REPORTS = {
    "total_listen_count": activity.total_listen_count,
    "day_of_week": activity.day_of_week,
    "genre_activity": activity.genre_activity,
    "top_artists": ranking(artist_rows),
    "artist_map": ranking(artist_map_rows),
    "top_recordings": ranking(recording_rows),
    "top_release_groups": ranking(release_group_rows),
    "total_listening_time": metadata.total_listening_time,
    "most_listened_year": metadata.most_listened_year,
    "top_genres": metadata.top_genres,
    "new_releases_of_top_artists": metadata.new_releases_of_top_artists,
    "total_new_artists_discovered": metadata.total_new_artists_discovered,
    # Add the largest arrays last so fewer PostgreSQL upserts rewrite them.
    "listens_per_day": activity.listens_per_day,
    "artist_evolution_activity": activity.artist_evolution_activity,
}


def year_in_music(year, stats=None):
    messages.validate_year(year)
    selected = list(REPORTS) if stats is None else list(dict.fromkeys(stats))
    if not selected or any(stat not in REPORTS for stat in selected):
        raise ValueError(f"Invalid Year in Music stats: {stats}")

    with bulk_stats_client() as client, ExitStack() as tables:
        window = Year(client, year, tables, selected)
        yield {"year": year, "type": messages.START}
        for stat in selected:
            for batch in chunked(REPORTS[stat](window), BATCH_SIZE):
                yield {"year": year, "type": messages.BATCH, "stat": stat, "data": batch}
        yield {"year": year, "type": messages.END}
