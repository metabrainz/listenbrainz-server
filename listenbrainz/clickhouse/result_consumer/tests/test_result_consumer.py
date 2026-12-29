import threading
from unittest.mock import patch

import requests

from listenbrainz.clickhouse.result_consumer.testing import ClickHouseResultConsumerTestCase


class ClickHouseResultConsumerCallbackTestCase(ClickHouseResultConsumerTestCase):

    def test_transient_failure_requeues_sitewide_result(self):
        report = {"type": "clk_sitewide", "stat": "artists", "stats_range": "month", "epoch": 7,
                  "from_ts": 0, "to_ts": 1, "data": [], "count": 0}
        self.publish_result(report, compression="zstd")
        with patch("listenbrainz.clickhouse.result_consumer.handlers.stats.insert_sitewide_stats",
                   side_effect=requests.Timeout):
            self.reader.callback(self.result_queue.get())
        retry = self.result_queue.get()
        self.assertTrue(retry.delivery_info["redelivered"])
        with patch("listenbrainz.clickhouse.result_consumer.handlers.stats.insert_sitewide_stats") as insert:
            self.reader.callback(retry)
        insert.assert_called_once_with("clickhouse_artists", "month", 0, 1, {"data": [], "count": 0, "stats_epoch": 7})
        self.assertEqual(self.queued_result_count(), 0)

    def test_transient_failure_requeues_batch(self):
        run_id = "20240201000000000000-00000000000000000007"
        row = {"user_id": 1, "data": []}
        batch = {"type": "clk_daily_activity", "stats_range": "month", "run_id": run_id, "epoch": 7,
                 "from_ts": 0, "to_ts": 1, "data": [row]}
        self.publish_result(batch)
        message = self.result_queue.get()
        with patch("listenbrainz.clickhouse.result_consumer.handlers.stats.insert",
                   side_effect=requests.Timeout) as insert:
            self.reader.callback(message)
        insert.assert_called_once_with(f"clickhouse_daily_activity_month_{run_id}", 0, 1, [{**row, "stats_epoch": 7}],
                                       key="user_id")
        redelivered = self.result_queue.get()
        self.assertIsNotNone(redelivered)
        self.assertTrue(redelivered.delivery_info["redelivered"])
        self.assertEqual(redelivered.body, message.body)
        with patch("listenbrainz.clickhouse.result_consumer.handlers.stats.insert") as insert:
            self.reader.callback(redelivered)
        insert.assert_called_once_with(f"clickhouse_daily_activity_month_{run_id}", 0, 1, [{**row, "stats_epoch": 7}],
                                       key="user_id")
        self.assertEqual(self.queued_result_count(), 0)

    def test_dispatches_message_to_handler(self):
        for compression in (None, "zstd"):
            with self.subTest(compression=compression):
                self.check_dispatch(compression)

    def check_dispatch(self, compression):
        message = {"type": "clk_test", "data": [{"user_id": 1, "count": 5}]}
        received = []

        def handler(response):
            received.append(response)
            self.reader.should_stop = True

        self.register_handler("clk_test", handler)
        self.reader.should_stop = False
        self.publish_result(message, compression)

        # stop the consumer even if the handler is never called
        timer = threading.Timer(10, setattr, (self.reader, "should_stop", True))
        timer.start()
        self.addCleanup(timer.cancel)
        self.reader.init_rabbitmq_connection()
        self.addCleanup(self.reader.connection.release)
        self.reader.run()

        self.assertEqual(received, [message])
        self.assertEqual(self.queued_result_count(), 0)
