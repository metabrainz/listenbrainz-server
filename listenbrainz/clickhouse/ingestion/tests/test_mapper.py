from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from flask import Flask

from listenbrainz.clickhouse.ingestion.enrichment import InvalidListenBatch
from listenbrainz.clickhouse.ingestion.mapper import LiveListenMapper
from listenbrainz.clickhouse.ingestion.queues import dead_letter_queue, publish_confirmed


MODULE = "listenbrainz.clickhouse.ingestion.mapper"


class TestLiveListenMapper(TestCase):

    def setUp(self):
        app = Flask(__name__)
        app.config.from_object("listenbrainz.config")
        name = f"test_clickhouse_mapper_{uuid4().hex}"
        app.config.update(
            UNIQUE_EXCHANGE=name, CLICKHOUSE_MAPPER_QUEUE=name, CLICKHOUSE_MAPPED_QUEUE=f"{name}_mapped",
            CLICKHOUSE_MAPPER_FUZZY=False,
        )
        self.worker = LiveListenMapper(app)
        self.addCleanup(self.worker.connection.release)
        self.message = MagicMock(body=b'[{"created_us": 123}]')
        self.enrich = self.enterContext(patch(MODULE + ".enrich_listens"))
        self.publish = self.enterContext(patch(MODULE + ".publish_confirmed"))
        self.engine = self.enterContext(patch(MODULE + ".listens_db.engine"))
        self.producer = self.enterContext(patch(MODULE + ".Producer"))

    def test_confirms_before_ack(self):
        self.enrich.return_value = [{"created_us": 123}]
        self.publish.side_effect = lambda *args: self.message.ack.assert_not_called()
        self.worker.receive(self.message)
        self.worker.flush()
        self.publish.assert_called_once_with(self.producer.return_value, self.worker.target, b'[{"created_us":123}]')
        self.message.ack.assert_called_once()
        connection = self.engine.connect.return_value.__enter__.return_value
        self.enrich.assert_called_once_with(connection.execution_options.return_value, [{"created_us": 123}],
                                            search_missing=True, fuzzy_mapper=None, require_event_id=True)

    def test_failed_lookup_or_publish_leaves_delivery_unacknowledged(self):
        self.enrich.side_effect = RuntimeError("DB unavailable")
        self.worker.receive(self.message)
        with self.assertRaises(RuntimeError):
            self.worker.flush()
        self.publish.assert_not_called()
        self.enrich.side_effect = None
        self.enrich.return_value = [{}]
        self.publish.side_effect = RuntimeError("lost confirm")
        self.worker.receive(self.message)
        with self.assertRaises(RuntimeError):
            self.worker.flush()
        self.message.ack.assert_not_called()
        self.message.reject.assert_not_called()

    def declare_queue(self):
        connection = self.worker.connection
        queue = self.worker.queue.bind(connection.default_channel)
        queue.declare()
        self.addCleanup(queue.exchange.delete)
        self.addCleanup(dead_letter_queue(queue).bind(connection.default_channel).delete)
        self.addCleanup(queue.delete)
        return queue

    def test_rabbitmq_redelivers_original_batch_after_publish_timeout(self):
        connection = self.worker.connection
        queue = self.declare_queue()
        publish_confirmed(connection.Producer(), queue, self.message.body)

        self.enrich.return_value = [{}]
        self.publish.side_effect = TimeoutError("confirm timeout")
        with self.assertRaises(TimeoutError):
            for _ in self.worker.consume(timeout=5):
                pass

        with connection.SimpleQueue(queue) as source:
            redelivered = source.get(timeout=5)
            self.assertTrue(redelivered.delivery_info["redelivered"])
            self.assertEqual(redelivered.body, self.message.body)
            redelivered.ack()

    def test_malformed_delivery_goes_to_dead_letter_queue_without_its_batch(self):
        bad = MagicMock(body=b'[{"created_us": "bad"}]')

        def enrich(connection, listens, **kwargs):
            if any(listen["created_us"] == "bad" for listen in listens):
                raise InvalidListenBatch("invalid source timestamp")
            return listens

        self.enrich.side_effect = enrich
        self.worker.receive(bad)
        self.worker.receive(self.message)
        self.worker.flush()
        bad.reject.assert_called_once_with(requeue=False)
        bad.ack.assert_not_called()
        self.message.ack.assert_called_once()
        self.publish.assert_called_once_with(self.producer.return_value, self.worker.target, b'[{"created_us":123}]')
