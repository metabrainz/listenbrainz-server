from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

import orjson
import psycopg2
from flask import current_app
from kombu import Exchange, Queue

from listenbrainz import config
from listenbrainz.clickhouse import popularity_messages as messages, queues
from listenbrainz.clickhouse.ingestion import changes, stats
from listenbrainz.clickhouse.query_worker import popularity
from listenbrainz.clickhouse.query_worker.listens import handlers
from listenbrainz.clickhouse.query_worker.listens.import_state import start_stats_epoch
from listenbrainz.clickhouse.query_worker.metadata_tables import MUSICBRAINZ_TABLES
from listenbrainz.clickhouse.query_worker.popularity_queries import mappings, popularity_snapshot, update_popularity
from listenbrainz.clickhouse.query_worker.popularity_queries.contributions import COUNT_QUERIES
from listenbrainz.clickhouse.query_worker.popularity_queries.totals import totals_query
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ClickHouseTestCase
from listenbrainz.clickhouse.query_worker.worker import ClickHouseQueryWorker
from listenbrainz.clickhouse.result_consumer.consumer import ClickHouseResultConsumer
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db import listens as listens_db
from listenbrainz.db.popularity import get_top_entity_for_artist


A, B, C, R, S, T, L, M, N, G = (UUID(int=i) for i in range(1, 11))


class PopularityTestCase(ClickHouseTestCase):
    def initialize_schema(self, client):
        handlers.init_schema()

    def setUp(self):
        super().setUp()
        self.session = self.enterContext(self.connection.connect(session_id=uuid4().hex))
        for table in MUSICBRAINZ_TABLES:
            if table.name in ("recording_length_cache", "artist_metadata_cache", "release_group_membership_cache"):
                self.client.command(f"CREATE TABLE {table.name} ({table.columns}) ENGINE = MergeTree "
                                    f"ORDER BY {table.order_by}")
        self.client.insert("artist_metadata_cache", [(11, A, "First")])
        self.client.insert("recording_length_cache", [(R, None, 21, False), (S, None, 21, True)])
        self.client.insert("release_group_membership_cache", [(L, G, 41), (M, G, 41)])

    def listen(self, user, recording=None, release=None, artists=(), year=2025, created_us=None):
        timestamp = datetime(year, 1, 1, tzinfo=timezone.utc)
        key = (user, timestamp, uuid4(), timestamp if created_us is None else created_us)
        changes.store_listens(self.client, [(*key, "Artist", None, "Album", release, "Track", recording, list(artists))])
        return key

    def calculate(self, epoch=1, incremental=False):
        with closing(update_popularity(self.session, epoch, incremental)) as queries:
            return {name: sorted(self.session.query(query).result_rows) for name, query in queries}

    def age_events(self):
        """Move earlier deliveries outside maintenance's overlap."""
        self.client.command(f"ALTER TABLE {changes.EVENTS} UPDATE inserted_at = now() - INTERVAL 1 DAY "
                            "WHERE true SETTINGS mutations_sync = 2")

    def test_init_schema_creates_popularity_tables_before_first_refresh(self):
        tables = self.client.query("""
            SELECT name FROM system.tables
             WHERE database = currentDatabase() AND startsWith(name, 'popularity_')
        """).result_rows
        self.assertEqual({name for (name,) in tables}, {
            "popularity_saved_artist_keys", "popularity_saved_recording_keys", "popularity_saved_group_membership",
            "popularity_user_artist", "popularity_user_recording", "popularity_user_release_group",
            "popularity_user_artist_recording", "popularity_user_artist_release_group",
        })
        self.assertEqual(self.client.command("SELECT count() FROM stats_publications"), 0)

    def test_user_contributions_and_group_changes(self):
        stats.ensure_stats(self.client)
        first = self.listen(1, T, N, [B])
        self.listen(2, T, L, [B])
        self.listen(2, R, N, [B])
        with popularity_snapshot(self.session) as bound:
            self.calculate(1)
        original = self.client.command("SELECT recording_id FROM popularity_saved_recording_keys "
                                       "WHERE recording_mbid = {mbid:UUID}", parameters={"mbid": T})
        self.assertLess(original, 0)
        self.client.insert("recording_length_cache", [(T, None, 22, False)])
        self.client.insert("release_group_membership_cache", [(N, G, 41)])
        self.listen(1, T, N, [B])
        self.listen(3, S, L, [C])
        self.client.command("""
            INSERT INTO user_listen_ingestions_live (epoch, user_id, day)
            VALUES (1, 1, '2025-01-01'), (1, 3, '2025-01-01')
        """)
        with popularity_snapshot(self.session, 1, 2, bound) as next_bound:
            self.assertEqual(self.session.command("SELECT count() FROM popularity_input"), 5)
            self.assertEqual(self.session.query("SELECT user_id FROM popularity_recount_users ORDER BY user_id").result_rows,
                             [(1,), (2,), (3,)])
            rows = self.calculate(2, incremental=True)
            self.assertEqual(rows["recording"], [(S, 1, 1), (T, 3, 2)])
            self.assertEqual(rows["release_group"], [(G, 5, 3)])
            self.assertEqual(rows["top_release_group"], [(B, G, 4, 2), (C, G, 1, 1)])
        self.assertEqual(self.client.query("""
            SELECT user_id, recording_id, listen_count, version FROM popularity_user_recording FINAL
             WHERE recording_id = {id:Int32} ORDER BY user_id
        """, parameters={"id": original}).result_rows, [(1, original, 2, 2), (2, original, 1, 1)])

        changes.store_deletions(self.client, [first])
        self.client.insert("deleted_user_history_live", [(3, first[3])])
        self.client.command("""
            INSERT INTO user_listen_ingestions_live (epoch, user_id, day)
            VALUES (2, 1, '2025-01-01'), (2, 3, '2025-01-01')
        """)
        with popularity_snapshot(self.session, 2, 3, next_bound):
            rows = self.calculate(3, incremental=True)
            self.assertEqual(rows["recording"], [(S, 0, 0), (T, 2, 2)])
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_recording FINAL WHERE user_id = 3"), 0)

    def test_group_move_includes_unchanged_listeners_in_both_groups(self):
        stats.ensure_stats(self.client)
        other = UUID(int=99)
        self.client.insert("release_group_membership_cache", [(N, other, 42)])
        self.listen(1, R, L, [A])
        self.listen(1, R, M, [A])
        self.listen(2, R, L, [B])
        self.listen(3, R, M, [A])
        self.listen(4, R, N, [A])
        with popularity_snapshot(self.session) as bound:
            self.calculate(1)

        # L moves, user 1 stays in G via M. Users 3 and 4 have no changed releases.
        self.client.command("TRUNCATE TABLE release_group_membership_cache")
        self.client.insert("release_group_membership_cache", [(L, other, 42), (M, G, 41), (N, other, 42)])
        with popularity_snapshot(self.session, 1, 2, bound):
            # Recount the previous listeners of G. User 4's counts come from the saved group totals.
            self.assertEqual(self.session.query("SELECT user_id FROM popularity_recount_users ORDER BY user_id").result_rows,
                             [(1,), (2,), (3,)])
            rows = self.calculate(2, incremental=True)
            self.assertEqual(rows["recording"], [])
            self.assertEqual(rows["release_group"], [(G, 2, 2), (other, 3, 3)])
            self.assertEqual(rows["top_release_group"],
                             [(A, G, 2, 2), (A, other, 2, 2), (B, G, 0, 0), (B, other, 1, 1)])

    def test_group_disappears_then_returns_without_new_listens(self):
        stats.ensure_stats(self.client)
        self.listen(1, R, L, [A])
        self.listen(2, S, N, [B])  # Still waiting for a group.
        with popularity_snapshot(self.session) as bound:
            self.calculate(1)

        self.client.command("TRUNCATE TABLE release_group_membership_cache")
        with popularity_snapshot(self.session, 1, 2, bound):
            self.assertEqual(self.session.query("SELECT user_id FROM popularity_recount_users").result_rows, [(1,)])
            rows = self.calculate(2, incremental=True)
            self.assertEqual(rows["release_group"], [(G, 0, 0)])
            self.assertEqual(rows["top_release_group"], [(A, G, 0, 0)])

        with popularity_snapshot(self.session, 2, 3, bound):
            self.assertEqual(self.session.command("SELECT count() FROM popularity_input"), 0)
            rows = self.calculate(3, incremental=True)
            self.assertEqual(rows["release_group"], [])

        self.client.insert("release_group_membership_cache", [(L, G, 41)])
        with popularity_snapshot(self.session, 3, 4, bound):
            self.assertEqual(self.session.query("SELECT user_id FROM popularity_recount_users").result_rows, [(1,)])
            rows = self.calculate(4, incremental=True)
            self.assertEqual(rows["release_group"], [(G, 1, 1)])
            self.assertEqual(rows["top_release_group"], [(A, G, 1, 1)])

    def test_listener_changes_with_unchanged_play_counts(self):
        stats.ensure_stats(self.client)
        self.listen(1, R)
        moved = self.listen(1, R)
        replaced = self.listen(1, S)
        with popularity_snapshot(self.session) as bound:
            self.calculate(1)

        changes.store_deletions(self.client, [moved, replaced])
        self.listen(2, R)
        self.listen(2, S)
        self.client.command("""
            INSERT INTO user_listen_ingestions_live (epoch, user_id, day)
            VALUES (1, 1, '2025-01-01'), (1, 2, '2025-01-01')
        """)
        with popularity_snapshot(self.session, 1, 2, bound):
            rows = self.calculate(2, incremental=True)
            # R gains a listener. S changes hands without changing either total.
            self.assertEqual(rows["recording"], [(R, 2, 2)])

    def test_only_new_listens_and_affected_keys_are_staged_for_additions(self):
        stats.ensure_stats(self.client)
        created = 1_779_000_000_123_456
        self.listen(1, R, L, [A], created_us=created)
        self.listen(1, T, L, [B], created_us=created)
        self.age_events()
        epoch = start_stats_epoch(self.client)
        with popularity_snapshot(self.session) as bound:
            self.calculate(epoch)

        # A new play on the same day and a backdated submission. The replay has the same instance key.
        self.listen(1, R, M, [A], created_us=created + 1)
        late = self.listen(1, S, M, [A], year=2004, created_us=created + 2)
        changes.store_listens(self.client, [(*late, "Artist", None, "Album", M, "Track", S, [A])])
        stats.maintain(self.client)
        # A different day written after maintenance belongs to a later refresh.
        self.listen(1, T, L, [B], year=2020, created_us=created + 3)
        next_epoch = start_stats_epoch(self.client)
        with popularity_snapshot(self.session, epoch, next_epoch, bound) as next_bound:
            self.assertEqual(next_bound, created + 2)
            self.assertEqual(self.session.command("SELECT count() FROM popularity_recount_users"), 0)
            self.assertEqual(self.session.command("SELECT count() FROM popularity_input"), 2)
            rows = {}
            with closing(update_popularity(self.session, next_epoch, incremental=True)) as queries:
                for name, query in queries:
                    if name == "artist":
                        # The current table is up to date before its query runs. The next one is untouched.
                        artist_epoch = self.client.command("SELECT max(version) FROM popularity_user_artist")
                        recording_epoch = self.client.command("SELECT max(version) FROM popularity_user_recording")
                        self.assertEqual((artist_epoch, recording_epoch), (next_epoch, epoch))
                    changed = self.session.command("SELECT count() FROM popularity_changes")
                    self.assertEqual(changed, 2 if name in ("recording", "top_recording") else 1, name)
                    rows[name] = sorted(self.session.query(query).result_rows)
            self.assertFalse(self.session.command("EXISTS TEMPORARY TABLE popularity_changes"))
            self.assertEqual(rows["recording"], [(R, 2, 1), (S, 1, 1)])
            self.assertEqual(rows["artist"], [(A, 3, 1)])
            # L already made the user a listener of G, including for artist A.
            self.assertEqual(rows["release_group"], [(G, 4, 1)])
            self.assertEqual(rows["top_release_group"], [(A, G, 3, 1)])

        # Overlap includes the previous batch again. The only outstanding play is on T.
        stats.maintain(self.client)
        epoch = start_stats_epoch(self.client)
        with popularity_snapshot(self.session, next_epoch, epoch, next_bound):
            self.assertEqual(self.session.command("SELECT user_id FROM popularity_recount_users"), 1)
            rows = self.calculate(epoch, incremental=True)
            self.assertEqual(rows["recording"], [(T, 2, 1)])

    def test_recount_covers_ties_corrections_and_deletions_alongside_additions(self):
        stats.ensure_stats(self.client)
        created = 1_779_000_000_123_456
        corrected = self.listen(1, R, L, [A], created_us=created - 1)
        deleted = self.listen(2, R, L, [A], created_us=created)
        self.listen(3, R, L, [A], created_us=created)
        self.listen(4, R, L, [A], created_us=created)
        self.age_events()
        epoch = start_stats_epoch(self.client)
        with popularity_snapshot(self.session) as bound:
            self.calculate(epoch)

        changes.store_listens(self.client, [(*corrected, "Artist", None, "Album", M, "Track", S, [B])])
        changes.store_deletions(self.client, [deleted])
        self.client.insert("deleted_user_history_live", [(3, created)])
        self.listen(4, R, L, [A], created_us=created)  # A tie, even though the instance is new.
        for user in (1, 2, 5):
            self.listen(user, T, N, [C], year=2026, created_us=created + 1)
        stats.maintain(self.client)
        next_epoch = start_stats_epoch(self.client)
        with popularity_snapshot(self.session, epoch, next_epoch, bound):
            self.assertEqual(self.session.query("SELECT user_id FROM popularity_recount_users "
                                                "ORDER BY user_id").result_rows, [(1,), (2,), (3,), (4,)])
            rows = self.calculate(next_epoch, incremental=True)
            self.assertEqual(rows["recording"], [(R, 2, 1), (S, 1, 1), (T, 3, 3)])
            self.assertEqual(rows["release_group"], [(G, 3, 2)])

    def test_all_five_outputs(self):
        self.listen(1, R, L, [A, B], year=2002)
        self.listen(1, R, M, [A, B])
        self.listen(2, R, L, [A])
        self.listen(3, S, M)  # A redirect, with no artist credits.
        self.listen(4, T, N, [C, C])  # Neither the release nor the recording is cached.
        self.listen(5, artists=[A])
        self.listen(6, R, L, [B], year=2001)
        with popularity_snapshot(self.session):
            rows = self.calculate()
            self.assertEqual(rows["artist"], [(A, 4, 3), (B, 2, 1), (C, 2, 1)])
            self.assertEqual(rows["recording"], [(R, 3, 2), (S, 1, 1), (T, 1, 1)])
            self.assertEqual(rows["release_group"], [(G, 4, 3)])
            self.assertEqual(rows["top_recording"], [(A, R, 3, 2), (B, R, 2, 1), (C, T, 2, 1)])
            self.assertEqual(rows["top_release_group"], [(A, G, 3, 2), (B, G, 2, 1)])

    def test_negative_ids_are_replaced_on_cache_refresh(self):
        self.listen(1, T, N, [B, C])
        self.listen(1, T, N, [B])
        with popularity_snapshot(self.session):
            rows = self.session.query("""
                SELECT recording_id, release_group_id, artist_ids
                  FROM popularity_input ORDER BY length(artist_ids)
            """).result_rows
            (recording, group, [artist]), second = rows
            self.assertTrue(all(i < 0 for i in (recording, group, artist, second[2][1])))
            self.assertNotEqual(artist, second[2][1])
            self.assertEqual(second[:2], (recording, group))
            self.assertEqual(second[2][0], artist)
            self.client.insert("recording_length_cache", [(T, None, 22, False)])
            self.client.insert("artist_metadata_cache", [(12, B, "Second"), (13, C, "Third")])
            self.client.insert("release_group_membership_cache", [(N, G, 41)])
            rows = self.calculate()
            self.assertEqual(rows["release_group"], [])
            self.assertEqual(rows["top_recording"], [(B, T, 2, 1), (C, T, 1, 1)])

        with popularity_snapshot(self.session):
            self.assertEqual(self.session.query("""
                SELECT recording_id, release_group_id, artist_ids
                  FROM popularity_input ORDER BY length(artist_ids)
            """).result_rows, [(22, 41, [12]), (22, 41, [12, 13])])
            rows = self.calculate()
            self.assertEqual(rows["top_recording"], [(B, T, 2, 1), (C, T, 1, 1)])
            self.assertEqual(rows["release_group"], [(G, 2, 1)])

    def test_snapshot_is_stable_until_next_run_and_honors_deletions(self):
        key = self.listen(1, R, L, [A])
        self.listen(2, T, N, [B])
        with popularity_snapshot(self.session):
            changes.store_deletions(self.client, [key])
            self.client.insert("deleted_user_history_live", [(2, key[3])])
            rows = self.calculate()
            self.assertEqual(rows["recording"], [(R, 1, 1), (T, 1, 1)])
        with popularity_snapshot(self.session):
            rows = self.calculate()
            self.assertEqual(rows["recording"], [])
            self.assertEqual(rows["artist"], [])

    def test_creation_bound_comes_from_the_staged_listens(self):
        created = 1_779_000_000_123_456
        self.listen(1, R, created_us=created)
        with popularity_snapshot(self.session) as bound:
            self.listen(1, R, created_us=created + 1)
            self.assertEqual(bound, created)
        with popularity_snapshot(self.session) as bound:
            self.assertEqual(bound, created + 1)

    def test_conflicting_ids_fail_before_aggregation(self):
        self.listen(1, R, L, [A, B])
        self.client.insert("artist_metadata_cache", [(11, B, "Conflict")])
        with self.assertRaisesRegex(ValueError, "Ambiguous popularity artist mapping"):
            with popularity_snapshot(self.session):
                self.fail("An ambiguous inverse mapping would multiply counts")
        self.set_artist_cache([(11, A, "First")])
        with popularity_snapshot(self.session):
            rows = self.calculate()
            self.assertEqual(rows["artist"], [(A, 1, 1), (B, 1, 1)])

    def publication_database(self):
        engine = self.create_postgres_database()
        self.enterContext(patch.object(listens_db, "engine", engine))
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE SCHEMA popularity")
        # Exercise the real transport without competing with other consumers in the test stack.
        current_app.config.update({name: getattr(config, name) for name in dir(config) if name.startswith("RABBITMQ_")})
        name = "test_popularity_" + uuid4().hex
        exchange = Exchange(name, "fanout")
        queue = Queue(name, exchange=exchange)
        self.enterContext(patch.object(queues, "CLICKHOUSE_RESULT_EXCHANGE", exchange))
        self.enterContext(patch.object(queues, "CLICKHOUSE_RESULT_QUEUE", queue))
        self.worker = ClickHouseQueryWorker()
        self.worker.init_rabbitmq_connection()
        self.addCleanup(self.worker.connection.release)
        self.addCleanup(self.worker.reset_producer)
        self.queue = queue(self.worker.connection.default_channel)
        self.queue.declare()
        self.addCleanup(self.queue.exchange.delete)
        self.addCleanup(self.queue.delete)
        self.consumer = ClickHouseResultConsumer()
        return engine

    def enqueue(self, **kwargs):
        # Finish the worker job with the consumer offline and no access to the listens database.
        with patch.object(listens_db, "engine", None), closing(functions["clickhouse.popularity"](**kwargs)) as results:
            return self.worker.push_to_result_queue(results)

    def consume(self):
        while delivery := self.queue.get():
            self.consumer.callback(delivery)

    def publish(self, **kwargs):
        self.enqueue(**kwargs)
        self.consume()

    def test_serialized_batches_can_wait_for_the_consumer(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R)
        self.listen(2, S)
        self.listen(3, T)
        with patch.object(popularity, "BATCH_SIZE", 2):
            self.assertEqual(self.enqueue(incremental=True), 4)
        self.listen(4, R)
        stats.maintain(self.client)
        self.assertEqual(self.enqueue(incremental=True), 1)
        with engine.connect() as conn:
            self.assertIsNone(conn.exec_driver_sql("SELECT to_regclass('popularity.recording')").scalar_one())

        received = []
        while delivery := self.queue.get():
            received.append(orjson.loads(delivery.body))
            self.consumer.callback(delivery)
        self.assertEqual([msg["type"] for msg in received], [
            messages.START, messages.BATCH, messages.BATCH, messages.END,
            messages.BATCH,
        ])
        self.assertEqual([len(msg["data"]) for msg in received if msg["type"] == messages.BATCH], [2, 1, 1])
        self.assertEqual(received[0], {"type": messages.START})
        self.assertFalse(received[1]["incremental"])
        self.assertEqual(received[3], {"type": messages.END})
        self.assertEqual(received[4], {
            "type": messages.BATCH, "table": "recording", "incremental": True,
            "data": [{"recording_mbid": str(R), "total_listen_count": 2, "total_user_count": 2}],
        })
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording ORDER BY 1").all(),
                             [(R, 2, 2), (S, 1, 1), (T, 1, 1)])

    def test_full_load_stages_rows_until_end(self):
        engine = self.publication_database()
        self.listen(1, R)
        self.publish()
        self.listen(2, R)
        self.assertEqual(self.enqueue(), 3)
        self.consumer.callback(self.queue.get())  # Start.
        self.consumer.callback(self.queue.get())  # Recording batch.
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 1, 1))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording_tmp").one(), (R, 2, 2))

        self.consumer.callback(self.queue.get())  # End.
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 2, 2))
            self.assertIsNone(conn.exec_driver_sql("SELECT to_regclass('popularity.recording_tmp')").scalar_one())

    def test_incremental_batches_replace_and_delete_live_rows(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        first = self.listen(1, R, artists=[A])
        self.publish()
        second = self.listen(2, R, artists=[A])
        stats.maintain(self.client)
        self.assertEqual(self.enqueue(incremental=True), 3)
        delivery = self.queue.get()
        batch = orjson.loads(delivery.body)
        self.assertEqual(batch["table"], "artist")
        self.assertTrue(batch["incremental"])
        self.consumer.callback(delivery)
        get_handler(messages.BATCH)(batch)
        with engine.connect() as conn:
            self.assertIsNone(conn.exec_driver_sql("SELECT to_regclass('popularity.artist_tmp')").scalar_one())
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 1, 1))
        self.consume()
        changes.store_deletions(self.client, [first, second])
        stats.maintain(self.client)
        self.publish(incremental=True)
        with engine.connect() as conn:
            for name in ("artist", "recording", "top_recording"):
                self.assertEqual(conn.exec_driver_sql(f"SELECT count(*) FROM popularity.{name}").scalar_one(), 0)

    def test_failure_after_first_write_before_any_batch_forces_a_rebuild(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R, artists=[A])
        self.publish()
        self.listen(2, R, artists=[A])
        stats.maintain(self.client)

        with patch.object(self.session, "query_rows_stream", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.worker.push_to_result_queue(popularity._refresh(self.session, incremental=True))
        self.assertIsNone(self.queue.get())
        self.assertIsNone(popularity._previous_publication(self.client))
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_artist FINAL"), 2)
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_recording FINAL"), 1)
        self.assertFalse(self.session.command("EXISTS TEMPORARY TABLE popularity_changes"))

        self.publish(incremental=True)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 2, 2))

    def test_broker_rejection_after_a_live_batch_forces_a_full_retry(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R, artists=[A])
        self.publish()
        self.listen(2, R, artists=[A])
        stats.maintain(self.client)
        publish = self.worker.publish

        def reject_second_batch(body):
            return orjson.loads(body)["table"] != "recording" and publish(body)

        with patch.object(self.worker, "publish", side_effect=reject_second_batch):
            with self.assertRaisesRegex(RuntimeError, "RabbitMQ rejected"):
                self.enqueue(incremental=True)
        self.consume()
        self.assertIsNone(popularity._previous_publication(self.client))
        # ClickHouse has updated the rejected batch's table, but has not started the next one.
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_recording FINAL"), 2)
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_artist_recording FINAL"), 1)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 1, 1))
        self.enqueue(incremental=True)
        start = self.queue.get()
        self.assertEqual(orjson.loads(start.body)["type"], messages.START)
        self.consumer.callback(start)
        self.consume()
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.top_recording").one(), (A, R, 2, 2))

    def test_init_schema_preserves_a_complete_baseline_and_repairs_a_missing_table(self):
        self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R)
        self.publish()
        checkpoint = popularity._previous_publication(self.client)
        self.assertIsNotNone(checkpoint)
        self.client.command("INSERT INTO stats_publications (stat, stats_range, epoch) VALUES ('artists', 'month', 7)")

        handlers.init_schema()
        self.assertEqual(popularity._previous_publication(self.client), checkpoint)
        self.assertEqual(self.client.command("SELECT listen_count FROM popularity_user_recording FINAL"), 1)

        self.client.command("DROP TABLE popularity_user_recording")
        for incremental in (False, True):
            with self.assertRaisesRegex(RuntimeError, "clickhouse init_schema"):
                self.enqueue(incremental=incremental)
            self.assertIsNone(self.queue.get())

        handlers.init_schema()
        self.assertIsNone(popularity._previous_publication(self.client))
        self.assertEqual(self.client.command("SELECT epoch FROM stats_publications FINAL WHERE stat = 'artists'"), 7)
        self.enqueue(incremental=True)
        start = self.queue.get()
        self.assertEqual(orjson.loads(start.body)["type"], messages.START)
        self.consumer.callback(start)
        self.consume()
        self.assertEqual(self.client.command("SELECT listen_count FROM popularity_user_recording FINAL"), 1)

    def test_creation_cutoff_alone_identifies_the_popularity_checkpoint(self):
        self.client.command("""
            INSERT INTO stats_publications (stat, stats_range, source, epoch, max_created_us)
            VALUES ('popularity', 'all_time', ['old-source'], 7, 0)
        """)
        self.assertEqual(popularity._previous_publication(self.client), (7, 0))

    def test_creation_checkpoint_upgrade_and_empty_publications(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        run = self.publish

        def checkpoint():
            return self.client.command("SELECT max_created_us FROM stats_publications FINAL WHERE stat = 'popularity'")

        run(incremental=True)
        self.assertEqual(checkpoint(), changes.NO_CUTOFF)
        # A deployment with the old checkpoint must rebuild even without a notification.
        self.client.command("ALTER TABLE stats_publications DROP COLUMN max_created_us")
        handlers.init_schema()
        created = 1_779_000_000_123_456
        self.listen(1, R, created_us=created)
        run(incremental=True)
        self.assertEqual(checkpoint(), created)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 1, 1))
        run(incremental=True)
        self.assertEqual(checkpoint(), created)

    def test_unchanged_totals_still_save_changed_user_contributions(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        first = self.listen(1, R)
        self.publish()
        changes.store_deletions(self.client, [first])
        second = self.listen(2, R)
        stats.maintain(self.client)
        self.assertEqual(self.enqueue(incremental=True), 0)
        self.assertEqual(self.client.query("SELECT user_id FROM popularity_user_recording FINAL").result_rows, [(2,)])
        changes.store_deletions(self.client, [second])
        stats.maintain(self.client)
        self.publish(incremental=True)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM popularity.recording").scalar_one(), 0)

    def test_incremental_publications_match_full_history(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        run = self.publish

        def verify():
            # Recount the snapshot directly so verification leaves the incremental baseline intact.
            with popularity_snapshot(self.session), engine.connect() as conn:
                for fields, query in COUNT_QUERIES.items():
                    name = fields[0] if len(fields) == 1 else f"top_{fields[1]}"
                    expected = self.session.query(totals_query(fields, f"({query})")).result_rows
                    actual = conn.exec_driver_sql(f"SELECT * FROM popularity.{name}").all()
                    self.assertEqual(sorted(actual), sorted(expected), name)

        first = self.listen(1, R, L, [A, B])
        self.listen(2, T, M, [B])
        self.listen(2, T, N, [B])
        run(incremental=True)  # No baseline yet.
        verify()
        self.age_events()
        created = 1_779_000_000_123_456
        self.listen(1, R, L, [A], year=2004, created_us=created)
        self.listen(3, S, N, [C], created_us=created + 1)
        self.client.insert("artist_metadata_cache", [(12, B, "Second")])
        self.client.insert("recording_length_cache", [(T, None, 22, False)])
        stats.maintain(self.client)
        checkpoint = "SELECT max_created_us FROM stats_publications FINAL WHERE stat = 'popularity'"
        run(incremental=True)
        self.assertEqual(self.client.command(checkpoint), created + 1)
        verify()

        # A cache refresh alone must update all affected groups, even with no listen notifications.
        self.client.insert("release_group_membership_cache", [(N, G, 41)])
        run(incremental=True)
        verify()
        self.client.command("TRUNCATE TABLE release_group_membership_cache")
        self.client.insert("release_group_membership_cache", [(L, G, 41), (N, UUID(int=99), 42)])
        run(incremental=True)
        verify()
        changes.store_deletions(self.client, [first])
        self.client.insert("deleted_user_history_live", [(2, created + 1), (3, created + 1)])
        stats.maintain(self.client)
        run(incremental=True)
        epoch, cutoff = popularity._previous_publication(self.client)
        self.assertEqual(self.enqueue(incremental=True), 0)
        after, next_cutoff = popularity._previous_publication(self.client)
        self.assertGreater(after, epoch)
        self.assertEqual(next_cutoff, cutoff)
        verify()

    def test_interrupted_mapping_save_forces_full_rebuild(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R, L, [A])
        self.publish()
        self.listen(2, R, L, [A])
        stats.maintain(self.client)

        # The last incremental batch is already in RabbitMQ when the worker saves the mappings.
        with patch.object(mappings, "save_mappings", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.enqueue(incremental=True)
        self.consume()
        self.assertIsNone(popularity._previous_publication(self.client))
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 2, 2))
        self.enqueue(incremental=True)
        start = self.queue.get()
        self.assertEqual(orjson.loads(start.body)["type"], messages.START)
        self.consumer.callback(start)
        self.consume()
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording").one(), (R, 2, 2))
        self.assertEqual(self.client.command("SELECT count() FROM popularity_user_recording FINAL"), 2)

    def test_manual_rebuild_recovers_a_failed_incremental_batch(self):
        engine = self.publication_database()
        stats.ensure_stats(self.client)
        self.listen(1, R, L, [A])
        self.publish()
        checkpoint = "SELECT epoch FROM stats_publications FINAL WHERE stat = 'popularity'"
        before = self.client.command(checkpoint)
        self.listen(2, R, L, [A])
        stats.maintain(self.client)
        with engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE popularity.top_release_group "
                                 "ADD CONSTRAINT stop_update CHECK (total_listen_count = 1)")
        with self.assertLogs(current_app.logger, level="ERROR") as errors:
            self.publish(incremental=True)
        self.assertIn("CheckViolation", errors.output[-1])
        self.assertNotEqual(self.client.command(checkpoint), before)
        with engine.begin() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.top_release_group").one(), (A, G, 1, 1))
            conn.exec_driver_sql("ALTER TABLE popularity.top_release_group DROP CONSTRAINT stop_update")

        # Only the last batch failed. A change to an unrelated key cannot repair that gap.
        self.listen(3, S)
        stats.maintain(self.client)
        self.publish(incremental=True)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.recording WHERE recording_mbid = %s",
                                                  (S,)).one(), (S, 1, 1))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.top_release_group").one(), (A, G, 1, 1))
        self.publish()
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 2, 2))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.top_release_group").one(), (A, G, 2, 2))

    def test_disconnected_consumer_retries_unacknowledged_batches_in_order(self):
        engine = self.publication_database()
        self.listen(1, R, L, [A])
        self.enqueue()
        self.consumer.callback(self.queue.get())  # Start.
        channel = self.worker.connection.channel()
        try:
            queue = queues.CLICKHOUSE_RESULT_QUEUE(channel)
            batch = queue.get()
            queue.get()  # A second batch is already in flight.
            with patch.object(engine, "begin", side_effect=psycopg2.OperationalError("disconnected")):
                with self.assertRaises(psycopg2.OperationalError):
                    self.consumer.callback(batch)
        finally:
            channel.close()
        self.consume()
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.artist").one(), (A, 1, 1))
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM popularity.top_release_group").one(), (A, G, 1, 1))

    def test_consumer_swaps_five_tables_atomically_and_preserves_releases_and_mlhd(self):
        engine = self.publication_database()
        with engine.begin() as conn:
            for name in ("release", "top_release"):
                conn.exec_driver_sql(f"CREATE TABLE popularity.{name} (release_mbid uuid)")
                conn.exec_driver_sql(f"INSERT INTO popularity.{name} VALUES (%s)", (M,))
            conn.exec_driver_sql("""
                CREATE TABLE popularity.mlhd_top_recording (
                    artist_mbid uuid, recording_mbid uuid, total_listen_count int, total_user_count int
                )
            """)
            conn.exec_driver_sql("INSERT INTO popularity.mlhd_top_recording VALUES (%s, %s, 8, 3)", (B, T))

        def verify_tables(count):
            with engine.connect() as conn:
                for table, keys in {
                    "artist": (B,), "recording": (T,), "release_group": (G,),
                    "top_recording": (B, T), "top_release_group": (B, G),
                }.items():
                    rows = conn.exec_driver_sql(f"SELECT * FROM popularity.{table}").all()
                    self.assertEqual(rows, [(*keys, count, count)], table)
                for name in ("release", "top_release"):
                    self.assertEqual(conn.exec_driver_sql(f"SELECT * FROM popularity.{name}").all(), [(M,)])
                self.assertEqual(conn.exec_driver_sql(
                    "SELECT count(*) FROM pg_indexes WHERE schemaname = 'popularity'"
                ).scalar_one(), 15)
                self.assertEqual(get_top_entity_for_artist(conn, "recording", str(B)), [
                    {"recording_mbid": str(T), "total_listen_count": count + 8, "total_user_count": count + 3},
                ])

        self.listen(1, T, L, [B])
        run = self.publish
        run()
        verify_tables(1)
        self.listen(2, T, L, [B])

        # PostgreSQL refuses the last DROP. Even tables already rotated must revert.
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE VIEW blocking_view AS SELECT * FROM popularity.top_release_group")
        with self.assertLogs(current_app.logger, level="ERROR") as errors:
            run()
        self.assertIn("DependentObjectsStillExist", errors.output[-1])
        verify_tables(1)
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP VIEW blocking_view")
        run()
        verify_tables(2)
