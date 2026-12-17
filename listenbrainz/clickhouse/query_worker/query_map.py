"""Maps request query names to their handlers."""

from listenbrainz.clickhouse.ingestion.stats import maintain_live_stats, trim_live_stats
from listenbrainz.clickhouse.query_worker.artists import artists
from listenbrainz.clickhouse.query_worker.daily_activity import daily_activity
from listenbrainz.clickhouse.query_worker.listen_sources import listen_sources
from listenbrainz.clickhouse.query_worker.listening_activity import listening_activity
from listenbrainz.clickhouse.query_worker.listens import handlers
from listenbrainz.clickhouse.query_worker.metadata_cache import update_metadata_cache
from listenbrainz.clickhouse.query_worker.recordings import recordings
from listenbrainz.clickhouse.query_worker.release_groups import release_groups

functions = {
    'clickhouse.listening_activity': listening_activity,
    'clickhouse.artists': artists,
    'clickhouse.recordings': recordings,
    'clickhouse.release_groups': release_groups,
    'clickhouse.daily_activity': daily_activity,
    'clickhouse.listen_sources': listen_sources,
    'clickhouse.schema.init': handlers.init_schema,
    'clickhouse.update_metadata_cache': update_metadata_cache,
    'clickhouse.maintain_live_stats': maintain_live_stats,
    'clickhouse.trim_live_stats': trim_live_stats,
    'clickhouse.import_full_dump': handlers.import_full_dump,
    'clickhouse.import_incremental_dump': handlers.import_incremental_dump,
}
