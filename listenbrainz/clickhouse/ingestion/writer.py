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
    def __init__(self, insert):
        self.insert = insert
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

    def flush(self):
        if not self.deliveries:
            return
        try:
            self.insert([row for _, rows in self.deliveries for row in rows])
        except InvalidEvent:
            # Attribute schema errors to their original deliveries. Retrying a
            # successful partial insert is safe under logical event deduplication.
            for message, rows in self.deliveries:
                try:
                    self.insert(rows)
                except InvalidEvent:
                    logger.exception("Dead-lettering invalid ClickHouse events")
                    message.reject(requeue=False)
                else:
                    message.ack()
        else:
            for message, _ in self.deliveries:
                message.ack()
        self.clear()


class IngestionWriter(ConsumerMixin):
    def __init__(self, config, client, *, deletes):
        self.connection = create_rabbitmq_connection(config)
        if deletes:
            self.queue = delete_queue(config)
            self.batch = DeliveryBatch(lambda rows: insert_deletions(client, rows))
        else:
            self.queue = mapped_queue(config)
            self.batch = DeliveryBatch(lambda rows: insert_listens(client, rows))

    def get_consumers(self, Consumer, channel):
        dead_letter_queue(self.queue)(channel).declare()
        return [Consumer(queues=[self.queue], on_message=self.batch.receive, prefetch_count=32)]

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
@click.option("--queue", type=click.Choice(["listens", "deletes"]), required=True,
              help="Consume mapped listens or deletion events.")
def main(queue):
    app = create_app()
    with app.app_context():
        while True:
            try:
                with closing(ClickHouseConnection.from_config().connect()) as client:
                    ensure_ingestion_schema(client)
                    IngestionWriter(app.config, client, deletes=queue == "deletes").run()
                    return
            except Exception:
                logger.exception("ClickHouse writer for %s disconnected, retrying deliveries", queue)
                time.sleep(3)


if __name__ == "__main__":
    main()
