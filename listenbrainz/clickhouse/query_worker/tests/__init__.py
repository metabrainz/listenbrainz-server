"""Database tests use the ClickHouse service started by ./test.sh.

Each test owns a fresh database. A missing server is a test failure, never a silent skip.
For a server outside Compose, set CLICKHOUSE_TEST_HOST/PORT/USERNAME/PASSWORD.
"""

import os
import unittest
from pathlib import Path
from uuid import uuid4

import clickhouse_connect
import pyarrow.parquet as pq
import requests
from flask import Flask
from sqlalchemy import create_engine

from listenbrainz import config, db
from listenbrainz.clickhouse.ingestion import changes, stats
from listenbrainz.clickhouse.ingestion.storage import ensure_ingestion_schema
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.metadata_tables import ARTIST_METADATA_CACHE
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db import couchdb

TEST_DATA_PATH = Path(__file__).resolve().parents[4] / "listenbrainz_spark" / "testdata"

# The columns of a listen, as in the Spark listen dumps (SPARK_LISTENS_SCHEMA).
LISTEN_COLUMN_NAMES = [
    "listened_at", "created", "user_id", "recording_msid", "artist_name", "artist_credit_id",
    "release_name", "release_mbid", "recording_name", "recording_mbid", "artist_credit_mbids",
]

# Tests write listens to this table. Each refresh stores the new ones in the live event store and runs
# the maintenance job, so tests can state their listens as rows. Every listen gets its own msid unless
# the test sets one.
CREATE_TEST_LISTENS = """
    CREATE TABLE listens (
        listened_at DateTime64(3), created DateTime64(3) DEFAULT now64(3), user_id UInt32,
        recording_msid UUID DEFAULT generateUUIDv4(), artist_name String, artist_credit_id Nullable(Int64),
        release_name Nullable(String), release_mbid Nullable(UUID), recording_name String,
        recording_mbid Nullable(UUID), artist_credit_mbids Array(UUID), stored UInt8 DEFAULT 0
    ) ENGINE = MergeTree ORDER BY (user_id, listened_at, recording_msid)
"""


def fixture_listens(*names) -> list[dict]:
    """The listens of the Spark fixture dumps ``names``."""
    return [row for name in names for path in sorted((TEST_DATA_PATH / name).glob("*.parquet"))
            for row in pq.read_table(path).to_pylist()]


class ClickHouseTestCase(unittest.TestCase):
    initialize_schema = staticmethod(ensure_ingestion_schema)
    mb_artists = ()

    def setUp(self):
        server = {
            "host": os.environ.get("CLICKHOUSE_TEST_HOST", "clickhouse"),
            "port": int(os.environ.get("CLICKHOUSE_TEST_PORT", "8123")),
            "username": os.environ.get("CLICKHOUSE_TEST_USERNAME", "listenbrainz"),
            "password": os.environ.get("CLICKHOUSE_TEST_PASSWORD", "listenbrainz"),
        }
        admin = clickhouse_connect.get_client(**server)
        self.addCleanup(admin.close)
        database = "test_listens_" + uuid4().hex
        admin.command(f"CREATE DATABASE {database}")
        self.addCleanup(admin.command, f"DROP DATABASE {database} SYNC")
        app = Flask(__name__)
        app.config.update({f"CLICKHOUSE_{key.upper()}": value for key, value in server.items()},
                          CLICKHOUSE_DATABASE=database)
        self.enterContext(app.app_context())
        self.connection = ClickHouseConnection.from_config()
        self.client = self.connection.connect()
        self.addCleanup(self.client.close)
        if self.mb_artists:
            self.set_artist_cache(self.mb_artists)
        self.initialize_schema(self.client)

    def create_postgres_database(self):
        url = db.create_test_database_connect_strings()["DB_CONNECT_ADMIN"]
        admin = create_engine(url, isolation_level="AUTOCOMMIT")
        self.addCleanup(admin.dispose)
        database = "test_clickhouse_" + uuid4().hex
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {database}")

        def drop_database():
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE {database}")

        self.addCleanup(drop_database)
        engine = create_engine(admin.url.set(database=database))
        self.addCleanup(engine.dispose)
        return engine

    def set_artist_cache(self, artists):
        table = ARTIST_METADATA_CACHE
        self.client.command(f"CREATE OR REPLACE TABLE {table.name} ({table.columns}) "
                            f"ENGINE = MergeTree ORDER BY {table.order_by}")
        self.client.insert(table.name, artists)

    def finished_queries(self, kind, table):
        self.client.command("SYSTEM FLUSH LOGS query_log")
        return self.client.command("""
            SELECT count() FROM system.query_log WHERE type = 'QueryFinish' AND query_kind = {kind:String}
               AND current_database = currentDatabase() AND has(tables, concat(currentDatabase(), '.', {table:String}))
        """, parameters={"kind": kind, "table": table})


class ListensTestCase(ClickHouseTestCase):
    """Tests that state their listens as rows of the listens test table."""

    def setUp(self):
        super().setUp()
        self.client.command(CREATE_TEST_LISTENS)
        stats.ensure_stats(self.client)

    def store_listens(self):
        """Store the listens added to the test table since the last call, then count them."""
        columns = ", ".join(LISTEN_COLUMN_NAMES)
        self.client.command(f"INSERT INTO {changes.EVENTS} (deleted, {columns}) "
                            f"SELECT 0, {columns} FROM listens WHERE NOT stored", settings={"async_insert": 0})
        self.client.command("ALTER TABLE listens UPDATE stored = 1 WHERE NOT stored", settings={"mutations_sync": 2})
        stats.maintain(self.client)
        # Each run rereads the events stored shortly before the previous run. Move them out of that
        # overlap, so that the next run, seconds later, notifies only the users with new events.
        self.client.command(f"ALTER TABLE {changes.EVENTS} UPDATE inserted_at = inserted_at - INTERVAL 1 DAY "
                            f"WHERE true", settings={"mutations_sync": 2})

    def delete_listens(self, where):
        """Delete the listens matching ``where``, as the ingestion writer stores a deletion."""
        columns = ", ".join(changes.INSTANCE_COLUMNS)
        self.client.command(f"INSERT INTO {changes.EVENTS} (deleted, {columns}) "
                            f"SELECT 1, {columns} FROM listens WHERE {where}", settings={"async_insert": 0})
        self.client.command(f"DELETE FROM listens WHERE {where}", settings={"lightweight_deletes_sync": 2})

    def load_fixture(self, *names):
        """Add the listens of the Spark fixture dumps ``names``."""
        rows = [dict(row, artist_credit_mbids=row["artist_credit_mbids"] or []) for row in fixture_listens(*names)]
        self.client.insert("listens", [[row[name] for name in LISTEN_COLUMN_NAMES] for row in rows],
                           column_names=LISTEN_COLUMN_NAMES)

    def load_spark_listens(self):
        self.load_fixture("full-dump-1", "incremental-dump-2", "incremental-dump-3")


class ActivityTestCase(ListensTestCase):
    def setUp(self):
        super().setUp()
        couchdb.init(config.COUCHDB_USER, config.COUCHDB_ADMIN_KEY, config.COUCHDB_HOSTS, f"test_{uuid4().hex}_")
        self.addCleanup(self.clean_databases)

    def database_for(self, message):
        stat = self.query_name.removeprefix("clickhouse.")
        database, = couchdb.list_databases(f"clickhouse_{stat}_{message['stats_range']}_")
        return database

    def clean_databases(self):
        for database in couchdb.list_databases(""):
            requests.delete(couchdb._get_database_url(database)).raise_for_status()

    def refresh(self, ranges, *, incremental=False):
        self.store_listens()
        messages = list(functions[self.query_name](ranges, incremental=incremental))
        for message in messages:
            self.assertNotIn("database", message)
            get_handler(message["type"])(message)
        return messages
