from uuid import uuid4

from listenbrainz.clickhouse.ingestion import storage
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.clickhouse.query_worker.tests import DumpImportTestCase, fixture_listens


def live_listen():
    return dict(kind="listen", user_id=18, event_id=71, listened_at_us=1_707_870_123_000_001,
                created_us=1_710_800_555_123_456, recording_msid=str(uuid4()),
                artist_name="Artist", release_name="Album", recording_name="Track",
                artist_credit_id=None, artist_credit_mbids=[], recording_mbid=None, release_mbid=None)


def backfilled(row):
    """A listen as the backfill stores it: a payload in changes.PAYLOAD_COLUMNS order."""
    return (row["user_id"], row["listened_at_us"], row["recording_msid"], row["created_us"], row["artist_name"],
            row["artist_credit_id"], row["release_name"], row["release_mbid"], row["recording_name"],
            row["recording_mbid"], row["artist_credit_mbids"])


class LiveListenStorageTest(IngestionTestCase):
    def setUp(self):
        super().setUp()
        self.row = live_listen()

    def effective(self):
        return self.client.query("SELECT user_id, toUnixTimestamp64Micro(created), toUnixTimestamp64Micro(listened_at)"
                                 " FROM effective_listens ORDER BY user_id").result_rows

    def test_exact_delete_beats_replay_and_newer_submission_survives(self):
        deletion = dict(self.row, kind="delete", event_id=72)
        storage.insert_deletions(self.client, [deletion])
        storage.insert_listens(self.client, [self.row])
        self.assertEqual(self.effective(), [])
        newer = dict(self.row, event_id=73, created_us=self.row["created_us"] + 1)
        storage.insert_listens(self.client, [newer, self.row, newer])
        storage.insert_deletions(self.client, [deletion])
        self.assertEqual(self.effective(), [(18, newer["created_us"], newer["listened_at_us"])])

    def test_replay_replaces_the_stored_mapping(self):
        remapped = dict(self.row, recording_name="Mapped track")
        storage.insert_listens(self.client, [self.row, dict(remapped, user_id=19)])
        storage.insert_listens(self.client, [remapped, dict(self.row, user_id=19)])
        self.assertEqual(self.client.query("SELECT recording_name FROM effective_listens ORDER BY user_id").result_rows,
                         [(remapped["recording_name"],), (self.row["recording_name"],)])

    def test_delete_after_merge_hides_listen_and_late_replay(self):
        storage.insert_listens(self.client, [self.row])
        storage.insert_deletions(self.client, [dict(self.row, kind="delete", event_id=72)])
        self.client.command("OPTIMIZE TABLE listen_stat_events FINAL")
        storage.insert_listens(self.client, [self.row])
        self.assertEqual(self.effective(), [])

    def test_history_cutoff_is_inclusive_monotonic_and_scoped_to_one_user(self):
        cutoff = dict(self.row, kind="delete_history", event_id=72)
        storage.insert_deletions(self.client, [cutoff])
        storage.insert_deletions(self.client, [dict(cutoff, created_us=cutoff["created_us"] - 1)])
        storage.insert_listens(self.client, [self.row, dict(self.row, user_id=19)])
        self.assertEqual(self.effective(), [(19, self.row["created_us"], self.row["listened_at_us"])])

    def test_invalid_delivery_writes_nothing(self):
        for insert, kind in ((storage.insert_listens, "listen"), (storage.insert_deletions, "delete")):
            for field in ("event_id", "recording_msid", "created_us"):
                row = dict(self.row, kind=kind)
                incomplete = row.copy()
                del incomplete[field]
                with self.subTest(kind=kind, field=field), self.assertRaises(storage.InvalidEvent):
                    insert(self.client, [row, incomplete])
        self.assertEqual(self.client.command("SELECT count() FROM listen_stat_events"), 0)


class LiveAndDumpStorageTest(DumpImportTestCase):
    def test_importing_and_dropping_dump_tables_preserves_live_listens(self):
        storage.ensure_ingestion_schema(self.client)
        live = live_listen()
        other = dict(live, user_id=19, event_id=72)
        storage.insert_listens(self.client, [live, other])
        storage.insert_deletions(self.client, [dict(other, kind="delete_history", event_id=73)])
        self.assertEqual(self.client.command("SELECT count() FROM deleted_user_history"), 0)

        self.load_fixture("full-dump-1")
        self.load_fixture("incremental-dump-2")
        self.assertEqual(set(self.listens()), fixture_listens("full-dump-1", "incremental-dump-2"))

        self.client.command("INSERT INTO deleted_user_history VALUES (18, '2026-01-01')")
        visible = "SELECT user_id FROM effective_listens"
        self.assertEqual(self.client.query(visible).result_rows, [(18,)])

        self.client.command("DROP VIEW listens_to_changes")
        self.client.command("DROP TABLE listens")
        self.client.command("DROP TABLE deleted_user_history")
        self.assertEqual(self.client.query(visible).result_rows, [(18,)])
        storage.insert_listens(self.client, [dict(other, event_id=74, created_us=other["created_us"] + 1)])
        self.assertCountEqual(self.client.query(visible).result_rows, [(18,), (19,)])
