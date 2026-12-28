"""ClickHouse sessions of the stats jobs, which read the live count tables."""
from contextlib import closing, contextmanager
from uuid import uuid4

from listenbrainz.clickhouse.ingestion.stats import CURRENT_VERSION, SCHEMA_VERSION
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import LISTEN_AGGREGATES
from listenbrainz.clickhouse.query_worker.listens.import_state import get_import_state


@contextmanager
def aggregate_client():
    connection = ClickHouseConnection.from_config()
    with closing(connection.connect(session_id=uuid4().hex, settings={"session_timeout": 3600},
                                    send_receive_timeout=7200, form_encode_query_params=True)) as client:
        if not client.command("EXISTS TABLE import_state") or get_import_state(client, SCHEMA_VERSION) < CURRENT_VERSION:
            # Only the maintenance job installs the live tables, so it never races another installer.
            raise RuntimeError("Live stats tables are not installed yet. "
                               "Run `manage.py clickhouse maintain_live_stats` first.")
        # Pin every table reference, including the publication fingerprint, for this stats session.
        client.command("SET " + ", ".join(f"param_{table.name} = '{table.name}_live'" for table in LISTEN_AGGREGATES))
        yield client


@contextmanager
def temporary_table(client, name, definition, parameters=None):
    client.command(f"CREATE TEMPORARY TABLE {name} {definition}", parameters=parameters)
    try:
        yield
    finally:
        client.command(f"DROP TEMPORARY TABLE {name} SETTINGS max_table_size_to_drop = 0")
