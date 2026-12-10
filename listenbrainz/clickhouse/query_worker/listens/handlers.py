"""Create the tables that the ClickHouse ingestion workers write to."""
from contextlib import closing

from listenbrainz.clickhouse.ingestion.storage import ensure_ingestion_schema
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection


def init_schema() -> list[dict]:
    with closing(ClickHouseConnection.from_config().connect()) as client:
        ensure_ingestion_schema(client)
    return [{"type": "clk_schema_initialization", "status": "success"}]
