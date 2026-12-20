"""Map deliveries from the dedicated unique-exchange binding into ClickHouse input."""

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

    def get_consumers(self, Consumer, channel):
        dead_letter_queue(self.queue).bind(channel).declare()
        return [Consumer(queues=[self.queue], on_message=self.process, prefetch_count=1)]

    def on_consume_ready(self, connection, channel, consumers, **kwargs):
        self.app.logger.info("ClickHouse mapper consuming %s and publishing to %s (fuzzy matching %s)",
                             self.queue.name, self.target.name, "on" if self.fuzzy_mapper else "off")

    def on_iteration(self):
        self.progress.maybe_log()

    def on_decode_error(self, message, exc):
        self.app.logger.error("Rejecting undecodable ClickHouse mapper delivery: %s", exc)
        message.reject(requeue=False)
        self.progress.add(rejected=1)

    def process(self, message):
        try:
            listens = orjson.loads(message.body)
        except orjson.JSONDecodeError as exc:
            self.on_decode_error(message, exc)
            return
        try:
            with listens_db.engine.connect() as connection:
                # Fuzzy matching can wait on an external service. Release the
                # statement's DB snapshot as soon as its cache lookup finishes.
                mapped = enrich_listens(connection.execution_options(isolation_level="AUTOCOMMIT"), listens,
                                        search_missing=True, fuzzy_mapper=self.fuzzy_mapper, require_event_id=True)
            if mapped:
                # Prefetch one keeps this channel free of other deliveries while
                # it waits for the mandatory publish and broker confirmation.
                publish_confirmed(Producer(message.channel), self.target, orjson.dumps(mapped))
        except InvalidListenBatch:
            self.app.logger.exception("Rejecting malformed listen batch from ClickHouse mapper queue")
            message.reject(requeue=False)
            self.progress.add(rejected=1)
            return
        except TimeoutError as exc:
            # ConsumerMixin treats socket.timeout bubbling out of drain_events
            # as an idle poll. Abandon the channel so this delivery is retried.
            raise RuntimeError("ClickHouse mapper timed out processing a delivery") from exc
        message.ack()
        self.progress.add(deliveries=1, listens=len(listens), mapped=len(mapped))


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
