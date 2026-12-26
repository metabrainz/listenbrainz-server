"""Per-user listens to their top genres in each UTC hour of the day, from the live hourly genre counts."""
import logging

from listenbrainz.clickhouse.ingestion.stats import GENRE_COUNTS_BACKFILLED
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import HOURLY_GENRE_COUNTS
from listenbrainz.clickhouse.query_worker.listens.aggregates import aggregate_client
from listenbrainz.clickhouse.query_worker.listens.import_state import get_import_state
from listenbrainz.clickhouse.query_worker.top_entities import query_entity_batches, refresh_top_entities, summed_counts


logger = logging.getLogger(__name__)

TOP_GENRES = 10

GENRE_COUNTS = summed_counts(HOURLY_GENRE_COUNTS, "hour, genre")

# As in Spark, each hour keeps the user's 10 most listened genres. Ties at the cutoff are broken by genre, which
# Spark leaves arbitrary.
TOP_GENRES_BY_HOUR = f"""
    SELECT user_id, genre, hour, listens FROM entity_counts
     ORDER BY user_id, hour, listens DESC, genre
     LIMIT {TOP_GENRES} BY user_id, hour
"""


def _genre_activity_rows(client, users, start, end, stats_range):
    for user_id, records in query_entity_batches(client, users, start, end, GENRE_COUNTS, TOP_GENRES_BY_HOUR):
        # Spark sorts the entries in ascending order of genre, hour and count. As in Spark, a user without a
        # listen to a recording with a genre has no genre activity. During an incremental refresh, the missing
        # row clears earlier activity.
        yield {"user_id": user_id, "data": [{"genre": genre, "hour": hour, "listen_count": listens}
                                            for _, genre, hour, listens in sorted(records)]}


def genre_activity(stats_ranges=None, incremental=False):
    with aggregate_client() as client:
        backfilled = get_import_state(client, GENRE_COUNTS_BACKFILLED)
    if not backfilled:
        # The cron queues this stat with the others, so wait quietly rather than fail its job.
        logger.warning("Skipping genre activity until `manage.py clickhouse backfill_genre_counts` completes")
        return
    # Each genre is resolved when a day is recounted, so a user's rows depend only on their counts.
    # TODO: unlike Spark, which joins the current genres on every run, the counts keep the genres a recording
    # had when its days were last recounted. A genre added or changed in MusicBrainz reaches listens already
    # counted only when their days are recounted. Matching Spark would mean recounting every genre count after
    # each metadata cache update.
    yield from refresh_top_entities("genre_activity", stats_ranges, HOURLY_GENRE_COUNTS, _genre_activity_rows,
                                    incremental)
