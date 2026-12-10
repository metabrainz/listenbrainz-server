"""Batch mapped listens and deletions into ClickHouse with manual acknowledgements."""
import logging
import time
from contextlib import closing

import click
import orjson
from kombu.mixins import ConsumerMixin

from listenbrainz.clickhouse.ingestion.queues import dead_letter_queue, delete_queue, mapped_queue
from listenbrainz.clickhouse.ingestion.storage import InvalidEvent, ensure_ingestion_schema, insert_deletions, insert_listens
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.rabbitmq import create_rabbitmq_connection
from listenbrainz.webserver import create_app

logger = logging.getLogger(__name__)
MAX_ROWS = 5_000
MAX_BYTES = 4 * 1024 * 1024
MAX_WAIT = 1.0


class DeliveryBatch:
    def __init__(self, client):
        self.client = client
        self.schema_ready = False
        self.clear()

    def clear(self):
        self.deliveries = []
        self.rows = 0
        self.size = 0
        self.deadline = 0

    def receive(self, message):
        try:
            rows = orjson.loads(message.body)
            if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
                raise ValueError("Expected a nonempty list of event objects")
            if any(row.get("schema_version", 1) != 1 for row in rows):
                raise ValueError("Unsupported event schema")
            # The mapper publishes only listens and the relay only deletions.
            if len({row.get("kind") == "listen" for row in rows}) != 1:
                raise ValueError("Expected either listens or deletions")
        except (ValueError, TypeError):
            logger.exception("Rejecting malformed ClickHouse delivery")
            message.reject(requeue=False)
            return
        if not self.deliveries:
            self.deadline = time.monotonic() + MAX_WAIT
        self.deliveries.append((message, rows))
        self.rows += len(rows)
        self.size += len(message.body)

    def ready(self):
        return bool(self.deliveries) and (
            self.rows >= MAX_ROWS or self.size >= MAX_BYTES or time.monotonic() >= self.deadline
        )

    def _insert(self, rows):
        if rows[0]["kind"] == "listen":
            insert_listens(self.client, rows)
        else:
            insert_deletions(self.client, rows)

    def _flush_run(self, deliveries):
        try:
            self._insert([row for _, rows in deliveries for row in rows])
        except InvalidEvent:
            # Attribute schema errors to their original deliveries. Storing an
            # event again replaces its row, so retrying a partial insert is safe.
            for message, rows in deliveries:
                try:
                    self._insert(rows)
                except InvalidEvent:
                    logger.exception("Dead-lettering invalid ClickHouse events")
                    message.reject(requeue=False)
                else:
                    message.ack()
        else:
            for message, _ in deliveries:
                message.ack()

    def flush(self):
        if not self.deliveries:
            return
        if not self.schema_ready:
            ensure_ingestion_schema(self.client)
            self.schema_ready = True
        # Rows are stored in any order: a delete row hides its listen whichever is stored first.
        for is_listen in (True, False):
            run = [delivery for delivery in self.deliveries if (delivery[1][0]["kind"] == "listen") == is_listen]
            if run:
                self._flush_run(run)
        self.clear()


class IngestionWriter(ConsumerMixin):
    def __init__(self, config, client):
        self.connection = create_rabbitmq_connection(config)
        self.queues = [mapped_queue(config), delete_queue(config)]
        self.batch = DeliveryBatch(client)

    def get_consumers(self, Consumer, channel):
        for queue in self.queues:
            dead_letter_queue(queue)(channel).declare()
        return [Consumer(queues=self.queues, on_message=self.batch.receive, prefetch_count=32)]

    def on_decode_error(self, message, exc):
        logger.warning("Dead-lettering undecodable ClickHouse delivery: %s", exc)
        message.reject(requeue=False)

    def on_connection_revived(self):
        # RabbitMQ redelivers any unacked messages. Delivery tags are channel-local.
        self.batch.clear()

    def on_iteration(self):
        # Flush outside drain_events callbacks: Kombu interprets socket.timeout
        # inside those callbacks as an idle poll, even after a partial ACK.
        if self.batch.ready():
            self.batch.flush()


@click.command()
def main():
    app = create_app()
    with app.app_context():
        while True:
            try:
                with closing(ClickHouseConnection.from_config().connect()) as client:
                    IngestionWriter(app.config, client).run()
                    return
            except Exception:
                logger.exception("ClickHouse writer disconnected, retrying deliveries")
                time.sleep(3)


if __name__ == "__main__":
    main()
