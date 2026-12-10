from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.listens.aggregates import LIVE_STREAM
from listenbrainz.clickhouse.query_worker.listens.deletions import delete_matching_listens
from listenbrainz.clickhouse.query_worker.listens.ftp import DumpType
from listenbrainz.clickhouse.query_worker.listens.load_dump import _load_parquet_files, merge_staged_listens, read_archive
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase, TEST_DATA_PATH, archive_parquet_files
from listenbrainz.clickhouse.query_worker.worker import ClickHouseQueryWorker
from listenbrainz.clickhouse.result_consumer.handlers import RetryClickHouseResult, get_handler
from listenbrainz.db import couchdb


class IncrementalStatsTestCase(ActivityTestCase):
    query_name = "clickhouse.daily_activity"

    @patch("listenbrainz.clickhouse.query_worker.stats.QUERY_USER_BATCH_SIZE", 2)
    def test_only_affected_users_for_each_stat(self):
        def insert(users, listened_at):
            self.client.command("""
                INSERT INTO listens (user_id, listened_at, created, artist_name, recording_name, release_name)
                SELECT arrayJoin({users:Array(UInt32)}), {day:Date}, '2024-01-15', 'Artist', 'Track', 'Album'
            """, parameters={"users": users, "day": listened_at})

        stats = ("daily_activity", "listening_activity", "artists", "recordings", "release_groups")
        insert([1, 2, 3], "2024-01-15")
        databases = {}
        with freeze_time("2024-02-01"):
            for stat in stats:
                self.query_name = f"clickhouse.{stat}"
                baseline = self.refresh(["all_time"], incremental=True)
                self.assertEqual([m["type"] for m in baseline], [f"clk_{stat}_start", f"clk_{stat}", f"clk_{stat}_end"])
                databases[stat] = self.database_for(baseline[-1])
                self.assertEqual(len(baseline[1]["data"]), 3)

        # Backdated, with the same submission timestamp as the original listens.
        insert([1, 4], "2024-01-10")
        delete_matching_listens(self.client, "listens", "user_id = 3", LIVE_STREAM)
        with freeze_time("2024-02-01 01:00"):
            for stat in stats:
                with self.subTest(stat=stat):
                    self.query_name = f"clickhouse.{stat}"
                    batch, = self.refresh(["all_time"], incremental=True)
                    self.assertEqual(batch["type"], f"clk_{stat}")
                    self.assertEqual(self.database_for(batch), databases[stat])
                    self.assertEqual({row["user_id"] for row in batch["data"]}, {1, 3, 4})

                    def fetch(user):
                        return couchdb.fetch_clickhouse_stats(f"clickhouse_{stat}_all_time_", user)

                    self.assertEqual(sum(row["listen_count"] for row in fetch(1)["data"]), 2)
                    self.assertEqual(sum(row["listen_count"] for row in fetch(2)["data"]), 1)
                    self.assertIsNone(fetch(3))
                    self.assertEqual(sum(row["listen_count"] for row in fetch(4)["data"]), 1)
                    self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_calendar_changes_and_independent_range_checkpoints(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
                (1, '2024-01-01'), (2, '2024-01-03'), (3, '2023-12-01')
        """)
        with freeze_time("2024-01-02"):
            self.refresh(["all_time", "this_month", "month"])
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (3, '2023-12-15')")
        with freeze_time("2024-01-03"):
            _, month, end = self.refresh(["this_month"], incremental=True)
            self.assertEqual({row["user_id"] for row in month["data"]}, {1, 2})
            self.assertTrue(end["type"].endswith("_end"))
            _, lifetime, end = self.refresh(["all_time"], incremental=True)
            self.assertEqual({row["user_id"] for row in lifetime["data"]}, {1, 2, 3})
            self.assertTrue(end["type"].endswith("_end"))
            december, = self.refresh(["month"], incremental=True)
            self.assertEqual([row["user_id"] for row in december["data"]], [3])
            self.assertTrue(december["incremental"])
        with freeze_time("2024-02-01"):
            empty = self.refresh(["this_month"], incremental=True)
            self.assertEqual([m["type"] for m in empty], ["clk_daily_activity_start", "clk_daily_activity_end"])
            self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_this_month_", 2))

    def test_rejected_incremental_batch_preserves_published_cursor(self):
        self.refresh(["all_time"])
        self.client.command("""
            INSERT INTO listens (user_id, listened_at)
            SELECT number + 1, toDateTime('2024-01-01') FROM numbers(26)
        """)
        worker = ClickHouseQueryWorker()
        with patch.object(type(self.connection), "from_config", return_value=self.connection), \
                patch.object(worker, "publish", side_effect=[True, False]), \
                closing(functions[self.query_name](["all_time"], incremental=True)) as messages:
            with self.assertRaisesRegex(RuntimeError, "RabbitMQ rejected"):
                worker.push_to_result_queue(messages)
        first, second = self.refresh(["all_time"], incremental=True)
        self.assertEqual((len(first["data"]), len(second["data"])), (25, 1))
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_interrupted_bulk_publication_is_rebuilt(self):
        self.refresh(["all_time"])
        with patch.object(type(self.connection), "from_config", return_value=self.connection), \
                closing(functions[self.query_name](["all_time"])) as messages:
            start = next(messages)
            get_handler(start["type"])(start)
        replacement, end = self.refresh(["all_time"], incremental=True)
        self.assertEqual((replacement["type"], end["type"]), ("clk_daily_activity_start", "clk_daily_activity_end"))
        self.assertNotEqual(start["run_id"], replacement["run_id"])

    def test_incremental_batch_only_updates_its_bulk_generation(self):
        baseline = self.refresh(["all_time"])[-1]
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
            old_batch, = functions[self.query_name](["all_time"], incremental=True)
            replacement = list(functions[self.query_name](["all_time"]))
            self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (2, '2024-01-01')")
            new_batch, = functions[self.query_name](["all_time"], incremental=True)
        handle = get_handler(new_batch["type"])
        self.assertEqual(old_batch["run_id"], baseline["run_id"])
        self.assertEqual(new_batch["run_id"], replacement[0]["run_id"])
        with self.assertRaises(RetryClickHouseResult):
            handle(new_batch)
        for message in replacement:
            get_handler(message["type"])(message)
        # A delayed batch for a retired generation must not write to its successor.
        with patch("listenbrainz.clickhouse.result_consumer.handlers.stats.insert") as insert:
            handle(old_batch)
            insert.assert_not_called()
        handle(new_batch)
        self.assertIsNotNone(couchdb.fetch_exact_data(self.database_for(new_batch), "2"))

    def test_out_of_order_incremental_batches_and_stale_replay(self):
        bulk = self.refresh(["all_time"])[-1]
        database = self.database_for(bulk)
        self.client.command("""
            INSERT INTO listens (user_id, listened_at)
            SELECT number + 1, toDateTime('2024-01-01') FROM numbers(26)
        """)
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            first, second = functions[self.query_name](["all_time"], incremental=True)
        for message in (second, second, first):
            get_handler(message["type"])(message)
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])

        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
        updated, = self.refresh(["all_time"], incremental=True)
        self.assertEqual(self.database_for(updated), database)
        get_handler(first["type"])(first)
        get_handler(bulk["type"])(bulk)
        self.assertEqual(couchdb.fetch_exact_data(database, "1")["data"][0]["listen_count"], 2)
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_full_dump_resets_incremental_progress(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (999999, '2024-01-01')")
        before = self.refresh(["all_time"])[-1]
        with TemporaryDirectory() as tmp:
            archive = archive_parquet_files(TEST_DATA_PATH / "full-dump-1", Path(tmp) / "dump.tar")
            members, _ = read_archive(archive)
            result = _load_parquet_files(members, self.connection, DumpType.FULL)
        self.assertFalse(result["errors"])
        self.assertEqual(self.client.command("SELECT count() FROM user_listen_ingestions"), 0)
        messages = self.refresh(["all_time"], incremental=True)
        after = messages[-1]
        self.assertEqual(after["type"], "clk_daily_activity_end")
        self.assertNotEqual(before["run_id"], after["run_id"])
        self.assertTrue(any(m.get("data") for m in messages))
        self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_all_time_", 999999))
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_listening_calendar_change_rebuilds_every_user(self):
        self.query_name = "clickhouse.listening_activity"
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01'), (2, '2024-01-03')")
        with freeze_time("2024-01-03"):
            self.refresh(["this_week"])
        with freeze_time("2024-01-04"):
            _, batch, end = self.refresh(["this_week"], incremental=True)
            self.assertTrue(end["type"].endswith("_end"))
            self.assertEqual({row["user_id"] for row in batch["data"]}, {1, 2})
            for user, last_count in [("1", 0), ("2", 1)]:
                doc = couchdb.fetch_exact_data(self.database_for(end), user)
                self.assertEqual(doc["data"][-1]["listen_count"], last_count)
            self.assertEqual(self.refresh(["this_week"], incremental=True), [])

    def test_published_runs_advance_while_deliveries_are_still_queued(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
        self.refresh(["all_time"])
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (2, '2024-01-01')")
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            pending = list(functions[self.query_name](["all_time"], incremental=True))
            self.assertEqual([m["type"] for m in pending], ["clk_daily_activity"])
            delete_matching_listens(self.client, "listens", "user_id = 2", LIVE_STREAM)
            newer = list(functions[self.query_name](["all_time"], incremental=True))
            self.assertEqual([m["type"] for m in newer], ["clk_daily_activity"])
            self.assertEqual(newer[0]["run_id"], pending[0]["run_id"])
            self.assertGreater(newer[0]["epoch"], pending[0]["epoch"])
        for message in newer + pending:
            get_handler(message["type"])(message)
        self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_all_time_", 2))

    def test_first_stats_job_upgrades_an_existing_installation(self):
        self.client.command("DROP VIEW user_listen_ingestions_mv")
        self.client.command("DROP TABLE user_listen_ingestions")
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
        first = self.refresh(["all_time"], incremental=True)
        self.assertEqual(first[-1]["type"], "clk_daily_activity_end")
        self.assertEqual(self.client.command("SELECT count() FROM user_listen_ingestions"), 0)
        self.client.command("INSERT INTO listens (user_id, listened_at, created) VALUES (2, '2024-01-02', '2024-01-15')")
        self.assertEqual(self.client.query("""
            SELECT user_id, toString(max(last_created)) FROM user_listen_ingestions GROUP BY user_id
        """).result_rows, [(2, "2024-01-15 00:00:00.000")])
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual([row["user_id"] for row in batch["data"]], [2])

    def test_corrected_listen_updates_ranking_once(self):
        self.query_name = "clickhouse.artists"
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, created, artist_name) VALUES
                (1, '2024-01-01', '2024-02-01', 'Old credit'), (2, '2024-01-02', '2024-02-01', 'Other')
        """)
        self.refresh(["all_time"])
        self.client.command("CREATE TABLE correction AS listens")
        self.client.command("""
            INSERT INTO correction SELECT * REPLACE (created + INTERVAL 1 DAY AS created, 'Corrected' AS artist_name)
            FROM listens WHERE user_id = 1
        """)
        merge_staged_listens(self.client, "correction")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual([user["user_id"] for user in batch["data"]], [1])
        self.assertEqual(batch["data"][0]["data"], [
            {"artist_name": "Corrected", "artist_mbid": None, "listen_count": 1}
        ])
        merge_staged_listens(self.client, "correction")
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])
