"""Annual listening activity from the live hourly and daily counts."""
import calendar
from datetime import timedelta

from listenbrainz.clickhouse.ingestion.stats import GENRE_COUNTS_BACKFILLED
from listenbrainz.clickhouse.query_worker.artist_evolution_activity import artist_evolution_rows
from listenbrainz.clickhouse.query_worker.genre_activity import genre_activity_rows
from listenbrainz.clickhouse.query_worker.listens.import_state import get_import_state
from listenbrainz.clickhouse.query_worker.listening_activity import calendar_buckets, listening_activity_rows


def total_listen_count(window):
    for user_id, total, _ in window.summary:
        yield {"user_id": user_id, "data": total}


def day_of_week(window):
    for user_id, _, weekday in window.summary:
        yield {"user_id": user_id, "data": calendar.day_name[weekday - 1]}


def listens_per_day(window):
    end = window.end.date()
    days = calendar_buckets(window.start, end, timedelta(days=1), "%d %B %Y")
    yield from listening_activity_rows(window.client, window.start, end, "day", days, None)


def genre_activity(window):
    if not get_import_state(window.client, GENRE_COUNTS_BACKFILLED):
        raise RuntimeError("Run `manage.py clickhouse backfill_genre_counts` before YIM genre activity")
    yield from genre_activity_rows(window.client, window.users, window.start, window.end, "year")


def artist_evolution_activity(window):
    yield from artist_evolution_rows(window.client, window.users, window.start, window.end, "year", all_artists=True)
