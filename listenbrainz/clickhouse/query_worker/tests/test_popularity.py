from contextlib import closing
from datetime import datetime, timezone
from uuid import UUID, uuid4

from listenbrainz.clickhouse.ingestion import changes, stats
from listenbrainz.clickhouse.query_worker.listens import handlers
from listenbrainz.clickhouse.query_worker.listens.import_state import start_stats_epoch
from listenbrainz.clickhouse.query_worker.metadata_tables import MUSICBRAINZ_TABLES
from listenbrainz.clickhouse.query_worker.popularity_queries import popularity_snapshot, update_popularity
from listenbrainz.clickhouse.query_worker.tests import ClickHouseTestCase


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
