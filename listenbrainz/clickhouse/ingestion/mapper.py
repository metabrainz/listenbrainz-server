"""Map deliveries from the dedicated unique-exchange binding into ClickHouse input."""

import socket
import time

import orjson
from kombu import Producer
from kombu.mixins import ConsumerMixin

from listenbrainz.clickhouse.ingestion.enrichment import InvalidListenBatch, enrich_listens
from listenbrainz.clickhouse.ingestion.queues import dead_letter_queue, mapped_queue, mapper_queue, publish_confirmed
from listenbrainz.db import listens as listens_db
from listenbrainz.mbid_mapping_writer.mbid_mapper import MBIDMapper
from listenbrainz.rabbitmq import create_rabbitmq_connection
from listenbrainz.utils import ProgressLog
from listenbrainz.webserver import create_app

# Mapping and publishing the deliveries RabbitMQ has already sent together
# amortizes the database and confirm round trips. The prefetch bounds a batch.
MAX_DELIVERIES = 500
MAX_LISTENS = 2_000
# How long the socket must stay quiet to end a batch. A zero timeout would make
# py-amqp drop a partially read frame instead of keeping it for the next read.
READY_TIMEOUT = 0.01


class LiveListenMapper(ConsumerMixin):

    def __init__(self, app):
        self.app = app
        self.queue = mapper_queue(app.config)
        self.target = mapped_queue(app.config)
        self.connection = create_rabbitmq_connection(app.config, transport_options={"confirm_publish": True})
        self.fuzzy_mapper = (
            MBIDMapper(remove_stop_words=True, retry_on_timeout=False) if app.config.get("CLICKHOUSE_MAPPER_FUZZY")
            else None
        )
        self.progress = ProgressLog(app.logger, "ClickHouse mapper",
                                    ("deliveries", "listens", "mapped", "rejected"))
        self.consumer_connection = None
        self.pending = []
        self.pending_listens = 0

    def get_consumers(self, Consumer, channel):
        dead_letter_queue(self.queue).bind(channel).declare()
        return [Consumer(queues=[self.queue], on_message=self.receive, prefetch_count=MAX_DELIVERIES)]

    def on_consume_ready(self, connection, channel, consumers, **kwargs):
        # ConsumerMixin consumes on a clone of self.connection.
        self.consumer_connection = connection
        self.app.logger.info("ClickHouse mapper consuming %s and publishing to %s (fuzzy matching %s)",
                             self.queue.name, self.target.name, "on" if self.fuzzy_mapper else "off")

    def on_connection_revived(self):
        # RabbitMQ redelivers any unacked messages. Delivery tags are channel-local.
        self.pending = []
        self.pending_listens = 0

    def on_iteration(self):
        # Flush outside drain_events callbacks: Kombu interprets socket.timeout
        # inside those callbacks as an idle poll.
        if self.pending:
            self.receive_ready()
            self.flush()
        self.progress.maybe_log()

    def receive_ready(self):
        """Add the deliveries RabbitMQ has already sent to the batch, until it is full."""
        while len(self.pending) < MAX_DELIVERIES and self.pending_listens < MAX_LISTENS:
            try:
                self.consumer_connection.drain_events(timeout=READY_TIMEOUT)
            except socket.timeout:
                return

    def on_decode_error(self, message, exc):
        self.app.logger.error("Rejecting undecodable ClickHouse mapper delivery: %s", exc)
        message.reject(requeue=False)
        self.progress.add(rejected=1)

    def receive(self, message):
        try:
            listens = orjson.loads(message.body)
        except orjson.JSONDecodeError as exc:
            self.on_decode_error(message, exc)
            return
        if not isinstance(listens, list):
            self.on_decode_error(message, "expected a list of listens")
            return
        self.pending.append((message, listens))
        self.pending_listens += len(listens)

    def _enrich(self, listens):
        with listens_db.engine.connect() as connection:
            # Fuzzy matching can wait on an external service. Release the
            # statement's DB snapshot as soon as its cache lookup finishes.
            return enrich_listens(connection.execution_options(isolation_level="AUTOCOMMIT"), listens,
                                  search_missing=True, fuzzy_mapper=self.fuzzy_mapper, require_event_id=True)

    def _enrich_deliveries(self, deliveries):
        """Map the deliveries together, or one at a time to find the malformed ones."""
        try:
            return deliveries, self._enrich([listen for _, listens in deliveries for listen in listens])
        except InvalidListenBatch:
            pass
        valid, mapped = [], []
        for message, listens in deliveries:
            try:
                mapped.extend(self._enrich(listens))
            except InvalidListenBatch:
                self.app.logger.exception("Rejecting malformed listen batch from ClickHouse mapper queue")
                message.reject(requeue=False)
                self.progress.add(rejected=1)
            else:
                valid.append((message, listens))
        return valid, mapped

    def flush(self):
        # Deliveries that arrive while waiting for the publish confirmation
        # join the next batch.
        deliveries, self.pending, self.pending_listens = self.pending, [], 0
        valid, mapped = self._enrich_deliveries(deliveries)
        if mapped:
            # A confirm timeout is a connection error to ConsumerMixin, which
            # reconnects so RabbitMQ redelivers the batch.
            # Each delivery is a (message, listens) pair, and all arrive on the consumer's channel.
            first_message, _ = deliveries[0]
            publish_confirmed(Producer(first_message.channel), self.target, orjson.dumps(mapped))
        for message, _ in valid:
            message.ack()
        self.progress.add(deliveries=len(valid), listens=sum(len(listens) for _, listens in valid),
                          mapped=len(mapped))


def main():
    app = create_app(use_pool=True, pool_size_overrides={"db": (1, 1), "listens": (1, 1), "meb": (1, 1)})
    with app.app_context():
        app.logger.info("ClickHouse mapper starting")
        while True:
            try:
                LiveListenMapper(app).run()
                return
            except Exception:
                app.logger.exception("ClickHouse mapper failed, retrying unacknowledged deliveries")
                time.sleep(3)


if __name__ == "__main__":
    main()
