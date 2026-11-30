import logging
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

import orjson
import psycopg2
from flask import Flask
from psycopg2.extras import execute_values
from sqlalchemy import create_engine

from listenbrainz.db import listens
from listenbrainz.listenstore.timescale_listenstore import TimescaleListenStore
from listenbrainz.timescale_writer.outbox import relay_batch, run_relay


class TestListenOutbox(unittest.TestCase):
    def setUp(self):
        uri = listens.create_test_listens_connect_strings()["DB_CONNECT"]
        schema = "outbox_test_" + uuid4().hex
        self.engine = create_engine(uri, connect_args={"options": f"-c search_path={schema},public"})
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            for table in ("listen", "listen_user_metadata", "listen_delete_metadata", "deleted_user_listen_history",
                          "listen_event_outbox"):
                conn.exec_driver_sql(f"CREATE TABLE {table} (LIKE public.{table} INCLUDING ALL)")
        self.addCleanup(self.drop_schema, schema)
        self.enterContext(patch.object(listens, "engine", self.engine))
        self.store = TimescaleListenStore(logging.getLogger(__name__))
        self.played = datetime(2026, 1, 2, 3, 4, 5, 456813, tzinfo=timezone.utc)
        self.created = datetime(2026, 1, 2, 5, 4, 5, 987654, tzinfo=timezone.utc)
        self.msid = str(uuid4())
        self.row = (self.played, self.created, 123, self.msid, '{"artist_name":"artist","track_name":"track"}')

    def drop_schema(self, schema):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

    def records(self):
        with self.engine.connect() as conn:
            return conn.exec_driver_sql("SELECT kind, payload FROM listen_event_outbox ORDER BY id").all()

    def test_mixed_user_batch_preserves_names_and_counts_only_accepted_listens(self):
        listens.insert([self.row])
        other_msid = uuid4()
        other = (self.played, self.created, 456, other_msid, '{"artist_name":"other","track_name":"track"}')
        duplicate = (*other[:-1], '{"artist_name":"later duplicate","track_name":"track"}')
        unnamed = (self.played, self.created, 789, self.msid, self.row[-1])
        name = "Renée's 100% mix"
        accepted = listens.insert([self.row, other, duplicate, unnamed], {123: "already present", 456: name})
        self.assertCountEqual(accepted, [(self.played, 456, str(other_msid)), (self.played, 789, self.msid)])
        records = self.records()
        self.assertEqual(len(records), 3)
        events = {event.payload["user_id"]: event.payload for event in records}
        self.assertIsNone(events[123]["user_name"])
        self.assertEqual(events[456]["user_name"], name)
        self.assertEqual(events[456]["track_metadata"]["artist_name"], "other")
        self.assertIsNone(events[789]["user_name"])
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT user_id, count FROM listen_user_metadata ORDER BY user_id").all(),
                             [(123, 1), (456, 1), (789, 1)])

    def test_duplicate_batch_and_exact_reincarnation(self):
        self.assertEqual(len(listens.insert([self.row, self.row], {123: "test-user"})), 1)
        self.assertEqual(listens.insert([self.row]), [])
        event, = self.records()
        self.assertEqual(event.payload["user_name"], "test-user")
        self.assertEqual(event.payload["created_us"] % 1000000, 987654)
        self.assertEqual(event.payload["listened_at_us"] % 1000000, 456813)

        self.store.delete_listen(self.played, 123, str(uuid4()))
        self.store.delete_listen(self.played, 123, self.msid)
        self.store.delete_listen(self.played, 123, self.msid)
        self.assertEqual(listens.delete_pending_listens(), [123])
        self.assertEqual(listens.delete_pending_listens(), [])
        # A direct importer may replay an older creation timestamp for the same key.
        replay_created = self.created - timedelta(seconds=3)
        replay = (self.played, replay_created, *self.row[2:])
        self.assertEqual(len(listens.insert([replay])), 1)
        initial, deleted, resubmitted = self.records()
        self.assertEqual(deleted.kind, "delete")
        self.assertEqual(deleted.payload["created_us"], initial.payload["created_us"])
        self.assertEqual(resubmitted.payload["created_us"], initial.payload["created_us"] - 3_000_000)
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT created FROM listen").scalar_one(), replay_created)

    def test_known_exact_request_cannot_target_resubmission_after_history_delete(self):
        listens.insert([self.row])
        self.store.delete_listen(self.played, 123, self.msid)
        listens.delete_user(123, self.created)
        replacement = (self.played, self.created + timedelta(microseconds=9), *self.row[2:])
        listens.insert([replacement])
        self.assertEqual(listens.delete_pending_listens(), [])
        initial, history, new, exact = self.records()
        self.assertEqual(history.kind, "delete_history")
        self.assertEqual(history.payload["created_us"], initial.payload["created_us"])
        self.assertEqual(exact.payload["created_us"], initial.payload["created_us"])
        self.assertEqual(new.payload["created_us"], initial.payload["created_us"] + 9)
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT count FROM listen_user_metadata").scalar_one(), 1)
            self.assertEqual(conn.exec_driver_sql("SELECT created FROM listen").scalar_one(), replacement[1])

    def test_account_deletion_covers_submissions_committed_after_the_request(self):
        # The request timestamp is a cutoff for a history reset. Retiring the
        # whole account must also delete the submission accepted before its task ran.
        request = self.created - timedelta(seconds=1)
        listens.insert([self.row])
        listens.delete_user(123, request)
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM listen").scalar_one(), 1)
        listens.delete_user(123, request, delete_metadata=True)
        initial, history, account = self.records()
        self.assertLess(history.payload["created_us"], initial.payload["created_us"])
        self.assertEqual(account.payload["created_us"], initial.payload["created_us"])
        with self.engine.connect() as db:
            cutoffs = db.exec_driver_sql(
                "SELECT max_created FROM deleted_user_listen_history ORDER BY id"
            ).scalars().all()
            self.assertEqual(cutoffs, [request, self.created])
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM listen").scalar_one(), 0)
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM listen_user_metadata").scalar_one(), 0)
        self.assertEqual(len(listens.insert([self.row])), 1)
        replay = self.records()[-1]
        self.assertEqual(replay.kind, "insert")
        self.assertEqual(replay.payload["created_us"], initial.payload["created_us"])

    def wait_for_blocked_transaction(self, connection):
        deadline = time.monotonic() + 5
        while not connection.exec_driver_sql("""
            SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'transactionid'
                            AND NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))
        """).scalar_one():
            if time.monotonic() >= deadline:
                self.fail("concurrent transaction did not reach the held row")
            time.sleep(0.01)

    def test_account_delete_keeps_metadata_for_a_concurrently_committed_listen(self):
        listens.insert([self.row])
        played = self.played + timedelta(seconds=10)
        created = self.created + timedelta(seconds=10)
        with ThreadPoolExecutor(max_workers=1) as pool, self.engine.connect() as writer:
            # Run the insert and outbox statement in one open transaction. The account
            # deletion can see the first listen but must wait to update this metadata row.
            with writer.connection.cursor() as cursor:
                execute_values(cursor, listens.INSERT_LISTENS_QUERY,
                               [(played, created, 123, self.msid, self.row[-1], "listener")],
                               template=listens.INSERT_LISTEN_TEMPLATE)
            deletion = pool.submit(listens.delete_user, 123, self.created, delete_metadata=True)
            self.wait_for_blocked_transaction(writer)
            writer.commit()
            deletion.result(timeout=5)

        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT listened_at, created FROM listen").one(), (played, created))
            self.assertEqual(db.exec_driver_sql("""
                SELECT count, min_listened_at, max_listened_at FROM listen_user_metadata WHERE user_id = 123
            """).one(), (1, played, played))
        original, concurrent, deletion = self.records()
        self.assertEqual([original.kind, concurrent.kind, deletion.kind], ["insert", "insert", "delete_history"])
        self.assertEqual(deletion.payload["created_us"], original.payload["created_us"])
        self.assertEqual(concurrent.payload["created_us"], original.payload["created_us"] + 10_000_000)

    def test_event_failure_rolls_back_its_chunk_and_resubmission_completes(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("""ALTER TABLE listen_event_outbox ADD CONSTRAINT reject_second
                                    CHECK ((payload->>'user_id')::integer <> 456)""")
        second = (*self.row[:2], 456, *self.row[3:])
        with patch.object(listens, "INSERT_BATCH_SIZE", 1), self.assertRaises(psycopg2.IntegrityError):
            listens.insert([self.row, second])
        with self.engine.begin() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT user_id FROM listen").scalars().all(), [123])
            self.assertEqual(conn.exec_driver_sql("SELECT count FROM listen_user_metadata").scalars().all(), [1])
            conn.exec_driver_sql("ALTER TABLE listen_event_outbox DROP CONSTRAINT reject_second")
        self.assertEqual(len(listens.insert([self.row, second])), 1)
        self.assertEqual([r.payload["user_id"] for r in self.records()], [123, 456])

    def test_publish_rollback_and_redelivery_keep_event_id(self):
        listens.insert([self.row])
        listens.delete_user(123, self.created + timedelta(days=1), delete_metadata=True)
        producer = Mock()
        config = {"UNIQUE_EXCHANGE": "unique-test", "UNIQUE_QUEUE": "unique-test"}
        with patch("listenbrainz.timescale_writer.outbox.publish_confirmed") as publish:
            publish.side_effect = OSError("lost confirmation")
            with self.assertRaises(OSError):
                relay_batch(self.engine, producer, config)
            ambiguous = orjson.loads(publish.call_args.args[2])
            publish.side_effect = None
            self.assertEqual(relay_batch(self.engine, producer, config, deletes=True), 1)
            self.assertEqual(orjson.loads(publish.call_args.args[2])[0]["kind"], "delete_history")
            self.assertEqual(relay_batch(self.engine, producer, config), 1)
            self.assertEqual(orjson.loads(publish.call_args.args[2]), ambiguous)
            self.assertEqual(relay_batch(self.engine, producer, config), 0)
            self.assertEqual(relay_batch(self.engine, producer, config, deletes=True), 0)
            self.assertEqual(ambiguous[0]["schema_version"], 1)
            self.assertGreater(ambiguous[0]["event_id"], 0)

    def test_relay_services_both_queues_after_a_publish_failure(self):
        listens.insert([self.row])
        listens.delete_user(123, self.created)
        app = Flask(__name__)
        app.config.update(UNIQUE_EXCHANGE="unique-test", UNIQUE_QUEUE="unique-test")
        with (
            patch("listenbrainz.timescale_writer.outbox.create_rabbitmq_connection") as connect,
            patch("listenbrainz.timescale_writer.outbox.publish_confirmed",
                  side_effect=[OSError("lost confirm"), None, None]) as publish,
            # Reconnect after the failure, then stop on the first idle poll.
            patch("listenbrainz.timescale_writer.outbox.time.sleep", side_effect=[None, KeyboardInterrupt]),
            self.assertRaises(KeyboardInterrupt),
        ):
            run_relay(app)
        self.assertEqual(connect.call_count, 2)
        events = [orjson.loads(call.args[2])[0] for call in publish.call_args_list]
        self.assertEqual([event["kind"] for event in events], ["delete_history", "insert", "delete_history"])
        self.assertEqual(events[0]["event_id"], events[2]["event_id"])
        with self.engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT count(published_at) FROM listen_event_outbox").scalar_one(), 2)

    def test_partial_streamed_publish_rolls_back_whole_claim(self):
        listens.insert([(self.played, self.created, 123, str(uuid4()), self.row[-1]) for _ in range(12)])
        config = {"UNIQUE_EXCHANGE": "unique-test", "UNIQUE_QUEUE": "unique-test"}
        producer = Mock()
        # Force both cursor fetches and confirmed message boundaries inside one claim.
        with patch("listenbrainz.timescale_writer.outbox.PAYLOAD_FETCH_SIZE", 2), \
                patch("listenbrainz.timescale_writer.outbox.MAX_LISTENS_PER_RMQ_MESSAGE", 5), \
                patch("listenbrainz.timescale_writer.outbox.publish_confirmed") as publish:
            publish.side_effect = [None, OSError("lost confirm")]
            with self.assertRaises(OSError):
                relay_batch(self.engine, producer, config)
            attempted = [call.args[2] for call in publish.call_args_list]
            self.assertEqual(len(attempted), 2)
            with self.engine.connect() as db:
                self.assertEqual(db.exec_driver_sql("SELECT count(published_at) FROM listen_event_outbox").scalar_one(), 0)
            publish.reset_mock(side_effect=True)
            self.assertEqual(relay_batch(self.engine, producer, config), 12)
            replay = [call.args[2] for call in publish.call_args_list]
            self.assertEqual(replay[:2], attempted)
            batches = [orjson.loads(body) for body in replay]
            self.assertEqual([len(batch) for batch in batches], [5, 5, 2])
            self.assertEqual(len({event["event_id"] for batch in batches for event in batch}), 12)
