from contextlib import closing
from unittest.mock import patch

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.clickhouse.query_worker.worker import ClickHouseQueryWorker
from listenbrainz.clickhouse.result_consumer.handlers import RetryClickHouseResult, get_handler
from listenbrainz.db import couchdb


class IncrementalStatsTestCase(ActivityTestCase):
    query_name = "clickhouse.daily_activity"

    def test_only_affected_users_for_each_stat(self):
        def insert(users, listened_at):
            self.client.command("""
                INSERT INTO listens (user_id, listened_at, created, artist_name, recording_name, release_name)
                SELECT arrayJoin({users:Array(UInt32)}), {day:Date}, '2024-01-15', 'Artist', 'Track', 'Album'
            """, parameters={"users": users, "day": listened_at})

        stats = ("daily_activity", "listening_activity", "artists", "recordings", "release_groups", "listen_sources")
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
        self.delete_listens("user_id = 3")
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

    def test_extension_clears_pending_history_before_maintenance(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, created) VALUES
                (1, '2024-01-01', '2024-01-01'), (1, '2024-01-01', '2024-01-02'),
                (2, '2024-01-01', '2024-01-01')
        """)
        with freeze_time("2024-01-02"):
            _, baseline, _ = self.refresh(["this_month"])
        database = self.database_for(baseline)
        self.assertEqual(couchdb.fetch_exact_data(database, "1")["data"][0]["listen_count"], 2)
        unchanged = couchdb.fetch_exact_data(database, "2")

        # The writer has stored the cutoff. Run the stats job directly because refresh() runs maintenance.
        self.client.command("INSERT INTO deleted_user_history_live VALUES (1, '2024-01-01')")
        with freeze_time("2024-01-03"):
            messages = list(functions[self.query_name](["this_month"], incremental=True))
            self.assertEqual([m["type"] for m in messages], ["clk_daily_activity"])
            batch, = messages
            self.assertEqual(batch["data"], [{"user_id": 1, "removed": True}])
            get_handler(batch["type"])(batch)
            self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_this_month_", 1))
            self.assertEqual(couchdb.fetch_exact_data(database, "2"), unchanged)

            # Maintenance makes the listen created after the cutoff visible again.
            self.refresh(["this_month"], incremental=True)
            self.assertEqual(couchdb.fetch_exact_data(database, "1")["data"][0]["listen_count"], 1)

    def test_extension_ignores_counts_deleted_before_publication(self):
        self.query_name = "clickhouse.artists"
        # Keep the older positive versions on disk when January 3 enters the range.
        self.client.command("SYSTEM STOP MERGES listen_stat_artists_counts")
        self.addCleanup(self.client.command, "SYSTEM START MERGES listen_stat_artists_counts")
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES
                (1, '2024-01-01', 'Kept'), (1, '2024-01-03', 'Deleted'), (2, '2024-01-03', 'Deleted')
        """)
        self.store_listens()
        self.delete_listens("artist_name = 'Deleted'")
        with freeze_time("2024-01-02"):
            _, baseline, _ = self.refresh(["this_month"])
        database = self.database_for(baseline)
        unchanged = couchdb.fetch_exact_data(database, "1")
        with freeze_time("2024-01-03"):
            self.assertEqual(self.refresh(["this_month"], incremental=True), [])
        self.assertEqual(couchdb.fetch_exact_data(database, "1"), unchanged)
        self.assertIsNone(couchdb.fetch_exact_data(database, "2"))

    def test_calendar_changes_and_independent_range_checkpoints(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
                (1, '2024-01-01'), (2, '2024-01-03'), (3, '2023-12-01')
        """)
        with freeze_time("2024-01-02"):
            all_time_database = self.database_for(self.refresh(["all_time", "this_month", "month"])[2])
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (3, '2023-12-15')")
        with freeze_time("2024-01-03"):
            # The ongoing month now ends after January 3, so only the users with listens that day are added.
            month, = self.refresh(["this_month"], incremental=True)
            self.assertTrue(month["incremental"])
            self.assertEqual([row["user_id"] for row in month["data"]], [2])
            for user in (1, 2):
                self.assertIsNotNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_this_month_", user))
            self.assertEqual(self.refresh(["this_month"], incremental=True), [])
            # all_time is extended the same way. User 3's backdated listen is a change.
            lifetime, = self.refresh(["all_time"], incremental=True)
            self.assertTrue(lifetime["incremental"])
            self.assertEqual({row["user_id"] for row in lifetime["data"]}, {2, 3})
            self.assertEqual(self.database_for(lifetime), all_time_database)
            to_ts = {user: couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_all_time_", user)["to_ts"]
                     for user in (1, 2)}
            self.assertLess(to_ts[1], to_ts[2])
            self.assertEqual(self.refresh(["all_time"], incremental=True), [])
            december, = self.refresh(["month"], incremental=True)
            self.assertEqual([row["user_id"] for row in december["data"]], [3])
            self.assertTrue(december["incremental"])
        with freeze_time("2024-02-01"):
            empty = self.refresh(["this_month"], incremental=True)
            self.assertEqual([m["type"] for m in empty], ["clk_daily_activity_start", "clk_daily_activity_end"])
            self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_this_month_", 2))

    def test_all_time_top_entities_extend_only_for_users_with_new_counts(self):
        # The January listen is already counted before the first publication. It falls on a day
        # between refreshes, so the worker must check every day added to the range.
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, release_name, recording_name) VALUES
            (1, '2023-12-31', 'Artist', 'Album', 'Song'), (2, '2023-12-31', 'Artist', 'Album', 'Song'),
            (2, '2024-01-01', 'Artist', 'Album', 'Song')
        """)
        for stat in ("artists", "release_groups", "recordings"):
            with self.subTest(stat=stat):
                self.query_name = f"clickhouse.{stat}"
                with freeze_time("2023-12-31"):
                    _, baseline, _ = self.refresh(["all_time"])
                    database = self.database_for(baseline)
                    unchanged = couchdb.fetch_exact_data(database, "1")
                    self.assertEqual(couchdb.fetch_exact_data(database, "2")["data"][0]["listen_count"], 1)

                with freeze_time("2024-01-02"):
                    messages = self.refresh(["all_time"], incremental=True)
                    self.assertEqual([m["type"] for m in messages], [f"clk_{stat}"])
                    batch, = messages
                    self.assertTrue(batch["incremental"])
                    self.assertEqual([row["user_id"] for row in batch["data"]], [2])
                    self.assertEqual(self.database_for(batch), database)
                    self.assertEqual(couchdb.fetch_exact_data(database, "1"), unchanged)
                    updated = couchdb.fetch_exact_data(database, "2")
                    self.assertEqual(updated["data"][0]["listen_count"], 2)
                    self.assertGreater(updated["to_ts"], unchanged["to_ts"])
                    self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_all_time_listening_activity_rebuilds_for_an_empty_new_year(self):
        self.query_name = "clickhouse.listening_activity"
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2023-12-31')")
        with freeze_time("2023-12-31"):
            _, baseline, _ = self.refresh(["all_time"])
            database = self.database_for(baseline)
        with freeze_time("2024-01-01"):
            messages = self.refresh(["all_time"], incremental=True)
            self.assertEqual([m["type"] for m in messages], [
                "clk_listening_activity_start", "clk_listening_activity", "clk_listening_activity_end"
            ])
            replacement = self.database_for(messages[-1])
            self.assertNotEqual(replacement, database)
            doc = couchdb.fetch_exact_data(replacement, "1")
            self.assertEqual([(row["time_range"], row["listen_count"]) for row in doc["data"][-2:]],
                             [("2023", 1), ("2024", 0)])
            self.assertEqual(self.refresh(["all_time"], incremental=True), [])

    def test_rejected_incremental_batch_preserves_published_cursor(self):
        self.refresh(["all_time"])
        self.client.command("""
            INSERT INTO listens (user_id, listened_at)
            SELECT number + 1, toDateTime('2024-01-01') FROM numbers(26)
        """)
        self.store_listens()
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
            self.store_listens()
            old_batch, = functions[self.query_name](["all_time"], incremental=True)
            replacement = list(functions[self.query_name](["all_time"]))
            self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (2, '2024-01-01')")
            self.store_listens()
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
        self.store_listens()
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
        self.store_listens()
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            pending = list(functions[self.query_name](["all_time"], incremental=True))
            self.assertEqual([m["type"] for m in pending], ["clk_daily_activity"])
            self.delete_listens("user_id = 2")
            self.store_listens()
            newer = list(functions[self.query_name](["all_time"], incremental=True))
            self.assertEqual([m["type"] for m in newer], ["clk_daily_activity"])
            self.assertEqual(newer[0]["run_id"], pending[0]["run_id"])
            self.assertGreater(newer[0]["epoch"], pending[0]["epoch"])
        for message in newer + pending:
            get_handler(message["type"])(message)
        self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_daily_activity_all_time_", 2))

    def test_corrected_listen_updates_ranking_once(self):
        self.query_name = "clickhouse.artists"
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, created, artist_name) VALUES
                (1, '2024-01-01', '2024-02-01', 'Old credit'), (2, '2024-01-02', '2024-02-01', 'Other')
        """)
        self.refresh(["all_time"])
        # The user deletes the listen and submits it again with another credit.
        self.client.command("""
            INSERT INTO listens SELECT * REPLACE (created + INTERVAL 1 DAY AS created, 'Corrected' AS artist_name,
                                                  0 AS stored)
            FROM listens WHERE user_id = 1
        """)
        self.delete_listens("user_id = 1 AND artist_name = 'Old credit'")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual([user["user_id"] for user in batch["data"]], [1])
        self.assertEqual(batch["data"][0]["data"], [
            {"artist_name": "Corrected", "artist_mbid": None, "listen_count": 1}
        ])
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])
