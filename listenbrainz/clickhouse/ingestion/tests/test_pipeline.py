from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import orjson
from flask import Flask
from kombu import Queue

from listenbrainz import config
from listenbrainz.clickhouse.ingestion.mapper import LiveListenMapper
from listenbrainz.clickhouse.ingestion.queues import (
    dead_letter_queue, delete_queue, mapped_queue, mapper_queue, publish_confirmed,
)
from listenbrainz.clickhouse.ingestion.writer import IngestionWriter
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.db import listens
from listenbrainz.listen_writer.outbox import relay_batch
from listenbrainz.rabbitmq import create_rabbitmq_connection


class IngestionPipelineTest(IngestionTestCase):
    def test_committed_delete_overtakes_mapping_and_newer_reinsert_survives(self):
        """Queue a listen and a replay, then delete the user's history before the mapper processes either copy.

        ClickHouse receives the deletion first. Both copies have a creation time equal to the
        deletion cutoff, so the history stays empty. Submitting the same recording and play time
        one second later gives it a creation time past the cutoff, so only that submission is visible.
        """
        # Own the outbox so the background relay started by ./test.sh cannot
        # consume these events. Mapping lookups use the normal schema.
        token = "pipeline_" + uuid4().hex
        uri = listens.create_test_listens_connect_strings()["DB_CONNECT"]
        self.addCleanup(setattr, listens, "engine", listens.engine)
        listens.init_db_connection(uri, connect_args={"options": f"-csearch_path={token},public"})
        engine = listens.engine
        self.addCleanup(engine.dispose)

        def drop_schema():
            with engine.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {token} CASCADE")

        with engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {token}")
            for table in ("listen", "listen_user_metadata", "listen_event_outbox",
                          "deleted_user_listen_history"):
                conn.exec_driver_sql(f"CREATE TABLE {token}.{table} (LIKE public.{table} INCLUDING ALL)")
        self.addCleanup(drop_schema)

        app = Flask(__name__)
        app.config.from_object(config)
        app.config.update(UNIQUE_QUEUE=token + "_legacy", UNIQUE_EXCHANGE=token + "_unique",
                          CLICKHOUSE_MAPPER_QUEUE=token + "_mapper", CLICKHOUSE_MAPPED_QUEUE=token + "_mapped",
                          CLICKHOUSE_DELETE_QUEUE=token + "_delete", CLICKHOUSE_MAPPER_FUZZY=False)
        with (
            create_rabbitmq_connection(app.config, transport_options={"confirm_publish": True}) as rabbit,
            rabbit.Producer() as producer,
            ExitStack() as cleanup,
        ):
            channel = producer.channel
            inbound = mapper_queue(app.config).bind(channel)
            mapped = mapped_queue(app.config).bind(channel)
            deletes = delete_queue(app.config).bind(channel)
            legacy = Queue(app.config["UNIQUE_QUEUE"], exchange=inbound.exchange, durable=True, channel=channel)
            for queue in (inbound, mapped, deletes):
                cleanup.callback(queue.exchange.delete)
                for entity in (dead_letter_queue(queue).bind(channel), queue):
                    entity.declare()
                    cleanup.callback(entity.delete)
            legacy.declare()
            cleanup.callback(legacy.delete)
            mapper = LiveListenMapper(app)
            writers = [IngestionWriter(app.config, self.client, deletes=flag) for flag in (True, False)]
            batches = {writer.queue.name: writer.batch for writer in writers}

            created = datetime(2025, 6, 7, 2, 0, 0, 123456, timezone.utc)
            msid = uuid4()

            def put_listen(submitted_at):
                track = (created, submitted_at, 231, msid, '{"artist_name":"artist","track_name":"track"}')
                self.assertEqual(len(listens.insert([track, track], {231: "listener"})), 1)
                self.assertEqual(relay_batch(engine, producer, app.config), 1)
                delivery = legacy.get(no_ack=True)
                event, = orjson.loads(delivery.body)
                self.assertEqual(event["user_name"], "listener")
                return delivery.body

            def consume(queue):
                batch = batches[queue.name]
                batch.receive(queue.get())
                batch.flush()

            original = put_listen(created)
            # A replay on the mapper subscription can arrive after the deletion.
            publish_confirmed(producer, inbound, original, direct_to_queue=True)
            self.assertIsNone(legacy.get())
            listens.delete_user(231, created)
            self.assertEqual(relay_batch(engine, producer, app.config, deletes=True), 1)
            consume(deletes)
            for _ in range(2):
                mapper.process(inbound.get())
                consume(mapped)
            self.assertEqual(self.client.command("SELECT count() FROM effective_listens"), 0)
            put_listen(created + timedelta(seconds=1))
            mapper.process(inbound.get())
            consume(mapped)
            effective = self.client.query("""
                SELECT user_id, toUnixTimestamp64Micro(created) - toUnixTimestamp64Micro(listened_at)
                  FROM effective_listens
            """).result_rows
            self.assertEqual(effective, [(231, 1_000_000)])
