from unittest.mock import patch

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.daily_activity import daily_activity_rows
from listenbrainz.clickhouse.query_worker.listens.aggregates import LIVE_STREAM
from listenbrainz.clickhouse.query_worker.listens.deletions import delete_matching_listens
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.clickhouse.result_consumer.handlers import RetryClickHouseResult, get_handler
from listenbrainz.db import couchdb


class DailyActivityTestCase(ActivityTestCase):
    query_name = "clickhouse.daily_activity"

    def test_rollup_batches_and_replacement(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at)
            SELECT number + 1, toDateTime('2024-01-01 09:00:00', 'UTC') FROM numbers(1001)
        """)
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
              (1, '2024-01-01 09:30:00'), (1, '2024-01-08 09:45:00'), (2, '2024-02-01 00:00:00'),
              (2, '2024-02-01 00:00:00.001'), (3, '2024-02-01 04:00:00')
        """)
        with freeze_time("2024-02-12 10:00:00"), \
                patch("listenbrainz.clickhouse.query_worker.daily_activity.daily_activity_rows",
                      wraps=daily_activity_rows) as query:
            messages = self.refresh(["all_time", "month"])
        self.assertEqual([len(call.args[3]) for call in query.call_args_list], [1000, 1, 1000, 1])
        for stats_range in ("all_time", "month"):
            batches = [m for m in messages if "data" in m and m["stats_range"] == stats_range]
            self.assertEqual([len(m["data"]) for m in batches], [25] * 40 + [1])
            self.assertCountEqual([row["user_id"] for m in batches for row in m["data"]], range(1, 1002))
            database = self.database_for(batches[0])
            doc = couchdb.fetch_exact_data(database, "1")
            self.assertEqual(doc["data"], [{"day": "Monday", "hour": 9, "listen_count": 3}])
            doc = couchdb.fetch_exact_data(database, "2")
            expected = [{"day": "Monday", "hour": 9, "listen_count": 1}]
            if stats_range == "all_time":
                expected.append({"day": "Thursday", "hour": 0, "listen_count": 2})
            self.assertEqual(doc["data"], expected)
            self.assertEqual(doc["to_ts"], 1707782399 if stats_range == "all_time" else 1706745600)
            doc = couchdb.fetch_exact_data(database, "3")
            self.assertEqual(len(doc["data"]), 2 if stats_range == "all_time" else 1)

        previous = self.database_for(batches[0])
        # A new snapshot must discard old users, even when the range becomes empty.
        delete_matching_listens(self.client, "listens", "1", LIVE_STREAM)
        with freeze_time("2024-02-12 11:00:00"):
            empty = self.refresh(["month"])
        self.assertEqual([m["type"] for m in empty], ["clk_daily_activity_start", "clk_daily_activity_end"])
        self.assertNotEqual(self.database_for(empty[-1]), previous)

    def test_bulk_end_retires_previous_database_before_late_batch(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01 00:00:00')")
        complete = self.database_for(self.refresh(["all_time"])[-1])
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            start, batch, end = functions["clickhouse.daily_activity"](["all_time"])
        with self.assertRaises(RetryClickHouseResult):
            get_handler(batch["type"])(batch)
        # A missing start must not retire the only database.
        with self.assertRaises(RetryClickHouseResult):
            get_handler(end["type"])(end)
        self.assertEqual(self.database_for(end), complete)
        get_handler(start["type"])(start)
        get_handler(end["type"])(end)
        database = self.database_for(end)
        self.assertNotEqual(database, complete)
        self.assertIsNone(couchdb.fetch_exact_data(database, "1"))

        # A replayed batch replaces its document and still counts as one user.
        for _ in range(2):
            get_handler(batch["type"])(batch)
        get_handler(end["type"])(end)
        self.assertEqual(couchdb.fetch_exact_data(database, "1")["data"][0]["listen_count"], 1)

    @freeze_time("2024-01-15 12:00:00")
    def test_each_range_reads_live_counts(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-02 09:00:00')")
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            messages = functions[self.query_name](["this_month", "all_time"])
            self.addCleanup(messages.close)
            first = next(m for m in messages if m["type"] == "clk_daily_activity")
            self.assertEqual((first["stats_range"], len(first["data"])), ("this_month", 1))
            self.assertEqual(next(messages)["type"], "clk_daily_activity_end")
            self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (2, '2024-01-03 10:00:00')")
            _, batch, end = messages
        self.assertEqual(end["stats_range"], "all_time")
        self.assertEqual({row["user_id"] for row in batch["data"]}, {1, 2})
        self.assertEqual(batch["to_ts"], 1705363199)

    @freeze_time("2024-01-01 12:00:00")
    def test_current_ranges_start_on_calendar_boundary(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
              (1, '2023-12-31 23:59:59'), (2, '2024-01-01 00:00:00'), (3, '2024-01-02 00:00:00')
        """)
        messages = self.refresh(["this_week", "this_month", "this_year", "all_time"])
        batches = [m for m in messages if m["type"] == "clk_daily_activity"]
        self.assertEqual(len(batches), 4)
        for batch in batches:
            users = {row["user_id"] for row in batch["data"]}
            if batch["stats_range"] == "all_time":
                self.assertEqual(users, {1, 2})
            else:
                self.assertEqual(batch["from_ts"], 1704067200)
                self.assertEqual(users, {2})
