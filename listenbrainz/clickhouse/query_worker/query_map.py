"""Maps request query names to their handlers."""

from listenbrainz.clickhouse.ingestion.stats import backfill_genre_counts, maintain_live_stats, trim_live_stats
from listenbrainz.clickhouse.query_worker.artist_evolution_activity import artist_evolution_activity
from listenbrainz.clickhouse.query_worker.artist_map import artist_map
from listenbrainz.clickhouse.query_worker.artists import artists
from listenbrainz.clickhouse.query_worker.daily_activity import daily_activity
from listenbrainz.clickhouse.query_worker.entity_listeners import entity_listeners
from listenbrainz.clickhouse.query_worker.era_activity import era_activity
from listenbrainz.clickhouse.query_worker.genre_activity import genre_activity
from listenbrainz.clickhouse.query_worker.listening_activity import listening_activity
from listenbrainz.clickhouse.query_worker.listens import handlers
from listenbrainz.clickhouse.query_worker.metadata_cache import update_metadata_cache
from listenbrainz.clickhouse.query_worker.popularity import popularity
from listenbrainz.clickhouse.query_worker.recordings import recordings
from listenbrainz.clickhouse.query_worker.release_groups import release_groups
from listenbrainz.clickhouse.query_worker.sitewide import sitewide_stats
from listenbrainz.clickhouse.query_worker.year_in_music import year_in_music

functions = {
    'clickhouse.listening_activity': listening_activity,
    'clickhouse.artists': artists,
    'clickhouse.artist_map': artist_map,
    'clickhouse.recordings': recordings,
    'clickhouse.release_groups': release_groups,
    'clickhouse.daily_activity': daily_activity,
    'clickhouse.entity_listeners': entity_listeners,
    'clickhouse.era_activity': era_activity,
    'clickhouse.artist_evolution_activity': artist_evolution_activity,
    'clickhouse.genre_activity': genre_activity,
    'clickhouse.sitewide_stats': sitewide_stats,
    'clickhouse.year_in_music': year_in_music,
    'clickhouse.schema.init': handlers.init_schema,
    'clickhouse.update_metadata_cache': update_metadata_cache,
    'clickhouse.popularity': popularity,
    'clickhouse.maintain_live_stats': maintain_live_stats,
    'clickhouse.trim_live_stats': trim_live_stats,
    'clickhouse.backfill_genre_counts': backfill_genre_counts,
}
