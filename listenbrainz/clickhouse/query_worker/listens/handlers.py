"""Initialize the ClickHouse ingestion, publication and popularity tables."""
from contextlib import closing

from listenbrainz.clickhouse.ingestion.storage import ensure_ingestion_schema
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.popularity_queries.schema import ensure_popularity_schema
from listenbrainz.clickhouse.query_worker.stats import ensure_publications


def init_schema() -> list[dict]:
    with closing(ClickHouseConnection.from_config().connect()) as client:
        ensure_ingestion_schema(client)
        ensure_publications(client)
        ensure_popularity_schema(client)
    return [{"type": "clk_schema_initialization", "status": "success"}]
