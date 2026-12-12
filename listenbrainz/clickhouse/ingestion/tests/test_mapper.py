from unittest import TestCase
from unittest.mock import MagicMock, patch

from listenbrainz.clickhouse.ingestion.enrichment import InvalidListenBatch
from listenbrainz.clickhouse.ingestion.mapper import LiveListenMapper


MODULE = "listenbrainz.clickhouse.ingestion.mapper"


class TestLiveListenMapper(TestCase):

    def setUp(self):
        self.worker = LiveListenMapper.__new__(LiveListenMapper)
        self.worker.app = MagicMock()
        self.worker.fuzzy_mapper = None
        self.worker.target = MagicMock()
        self.message = MagicMock(body=b'[{"created_us": 123}]')
        self.enrich = self.enterContext(patch(MODULE + ".enrich_listens"))
        self.publish = self.enterContext(patch(MODULE + ".publish_confirmed"))
        self.engine = self.enterContext(patch(MODULE + ".listens_db.engine"))
        self.producer = self.enterContext(patch(MODULE + ".Producer"))

    def test_confirms_before_ack(self):
        self.enrich.return_value = [{"created_us": 123}]
        self.publish.side_effect = lambda *args: self.message.ack.assert_not_called()
        self.worker.process(self.message)
        self.publish.assert_called_once_with(self.producer.return_value, self.worker.target, b'[{"created_us":123}]')
        self.message.ack.assert_called_once()
        connection = self.engine.connect.return_value.__enter__.return_value
        self.enrich.assert_called_once_with(connection.execution_options.return_value, [{"created_us": 123}],
                                            search_missing=True, fuzzy_mapper=None, require_event_id=True)

    def test_failed_lookup_or_publish_leaves_delivery_unacknowledged(self):
        self.enrich.side_effect = RuntimeError("DB unavailable")
        with self.assertRaises(RuntimeError):
            self.worker.process(self.message)
        self.publish.assert_not_called()
        self.enrich.side_effect = None
        self.enrich.return_value = [{}]
        self.publish.side_effect = RuntimeError("lost confirm")
        with self.assertRaises(RuntimeError):
            self.worker.process(self.message)
        self.message.ack.assert_not_called()
        self.message.reject.assert_not_called()

    def test_publish_timeout_forces_redelivery_instead_of_an_idle_poll(self):
        self.enrich.return_value = [{}]
        self.publish.side_effect = TimeoutError("confirm timeout")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.worker.process(self.message)
        self.message.ack.assert_not_called()
        self.message.reject.assert_not_called()

    def test_invalid_wire_json_is_dead_lettered_before_database_access(self):
        self.message.body = b"invalid JSON"
        self.worker.process(self.message)
        self.message.reject.assert_called_once_with(requeue=False)
        self.engine.connect.assert_not_called()

    def test_malformed_delivery_goes_to_dead_letter_queue(self):
        self.enrich.side_effect = InvalidListenBatch("missing source timestamp")
        self.worker.process(self.message)
        self.message.reject.assert_called_once_with(requeue=False)
        self.message.ack.assert_not_called()
        self.publish.assert_not_called()
