from unittest.mock import patch
from uuid import UUID

import orjson

from listenbrainz.clickhouse import yim_messages as messages
from listenbrainz.clickhouse.query_worker.metadata_tables import MUSICBRAINZ_TABLES
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ListensTestCase
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db import listens as listens_db


ARTIST, GUEST, TRACK, OTHER, RELEASE, GROUP = (str(UUID(int=i)) for i in range(1, 7))


def deliver(message):
    get_handler(message["type"])(orjson.loads(orjson.dumps(message)))


class YearInMusicTestCase(ListensTestCase):
    def setUp(self):
        super().setUp()
        for table in MUSICBRAINZ_TABLES:
            self.client.command(f"CREATE TABLE IF NOT EXISTS {table.name} ({table.columns}) "
                                f"ENGINE = MergeTree ORDER BY {table.order_by}")

    def reports(self, *stats):
        self.store_listens()
        result = {}
        for message in functions["clickhouse.year_in_music"](2024, stats or None):
            if message["type"] == messages.BATCH:
                for row in message["data"]:
                    result.setdefault(message["stat"], {})[row["user_id"]] = row["data"]
        return result

    def database(self):
        engine = self.create_postgres_database()
        self.enterContext(patch.object(listens_db, "engine", engine))
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE SCHEMA statistics")
        return engine

    def test_invalid_year_and_stats(self):
        for args in [(2001,), ("2024",), (2149,), (2024, []), (2024, ["unknown"])]:
            with self.assertRaises(ValueError):
                list(functions["clickhouse.year_in_music"](*args))

    def test_comparison_merges_reports_and_swaps_only_on_end(self):
        engine = self.database()
        start = {"year": 2024, "type": messages.START}
        batch = {"year": 2024, "type": messages.BATCH, "stat": "total_listen_count"}
        end = {"year": 2024, "type": messages.END}
        deliver(start)
        deliver({**batch, "data": [{"user_id": 1, "data": 3}]})
        deliver(end)

        deliver(start)
        deliver({**batch, "data": [{"user_id": 2, "data": 4}]})
        deliver({**batch, "stat": "day_of_week", "data": [{"user_id": 2, "data": "Monday"}]})
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024").all(),
                             [(1, {"total_listen_count": 3})])
        deliver(end)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024").all(),
                             [(2, {"total_listen_count": 4, "day_of_week": "Monday"})])
            self.assertEqual(conn.exec_driver_sql(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'statistics'"
            ).scalars().all(), ["clickhouse_year_in_music_2024"])

    def test_new_comparison_discards_unfinished_rows(self):
        engine = self.database()
        start = {"year": 2024, "type": messages.START}
        deliver(start)
        deliver({"year": 2024, "type": messages.BATCH, "stat": "total_listen_count",
                 "data": [{"user_id": 1, "data": 3}]})
        deliver(start)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024_tmp").all(),
                             [])

    def test_year_in_music_reads_existing_counts_without_running_maintenance(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
        self.store_listens()
        self.delete_listens("user_id = 1")

        start, batch, end = functions["clickhouse.year_in_music"](2024, ["total_listen_count"])
        self.assertEqual(start, {"year": 2024, "type": messages.START})
        self.assertEqual(batch, {"year": 2024, "type": messages.BATCH, "stat": "total_listen_count",
                                 "data": [{"user_id": 1, "data": 1}]})
        self.assertEqual(end, {"year": 2024, "type": messages.END})
        self.assertEqual(self.reports("total_listen_count"), {})

    def test_listen_counts_use_surviving_listens_in_the_utc_year(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
            (1, '2023-12-31 23:59:59'), (1, '2024-01-01'), (1, '2024-12-31 23:59:59.999'),
            (1, '2025-01-01'), (2, '2024-01-01'), (3, '2024-01-01')
        """)
        self.store_listens()
        self.delete_listens("user_id = 2")
        self.client.command("INSERT INTO deleted_user_history_live VALUES (3, '2099-01-01')")
        self.assertEqual(self.reports("total_listen_count"), {"total_listen_count": {1: 2}})
