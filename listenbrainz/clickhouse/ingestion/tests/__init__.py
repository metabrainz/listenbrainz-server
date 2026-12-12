from listenbrainz.clickhouse.ingestion.storage import ensure_ingestion_schema
from listenbrainz.clickhouse.query_worker.tests import ClickHouseTestCase


class IngestionTestCase(ClickHouseTestCase):
    initialize_schema = staticmethod(ensure_ingestion_schema)
