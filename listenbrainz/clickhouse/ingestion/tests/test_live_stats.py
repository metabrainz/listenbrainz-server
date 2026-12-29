from contextlib import contextmanager
from datetime import date, timedelta
from uuid import UUID, uuid4

from clickhouse_connect.driver.exceptions import DatabaseError

from listenbrainz.clickhouse.ingestion import changes, stats, storage
from listenbrainz.clickhouse.ingestion.stats import CURRENT_VERSION, SCHEMA_VERSION
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.clickhouse.ingestion.tests.test_listens import backfilled, live_listen
from listenbrainz.clickhouse.query_worker.listens.import_state import (
    CREATE_IMPORT_STATE, STATS_EPOCH, get_import_state, set_import_state,
)
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ClickHouseTestCase


COUNTS = ("hourly_listen_counts", "user_artist_stats_daily", "user_release_group_stats_daily",
          "user_recording_stats_daily", "user_genre_stats_hourly")
# The recording of the test listens, with a genre so that every count table counts them.
RECORDING = "5c5c3cd4-6b9e-4a40-9f8b-3f0b0d0c0e11"


def add_genre(client):
    client.command("CREATE TABLE IF NOT EXISTS recording_genre_cache "
                   "(recording_mbid UUID, genre String, genre_count Int64) ENGINE = MergeTree ORDER BY recording_mbid")
    client.insert("recording_genre_cache", [(UUID(RECORDING), "rock", 1)])


class LiveStatsTestMixin:
    def insert_listens(self, rows):
        """Store listens, then run the query worker's maintenance."""
        storage.insert_listens(self.client, rows)
        stats.maintain(self.client)

    def insert_deletions(self, events):
        storage.insert_deletions(self.client, events)
        stats.maintain(self.client)

    @contextmanager
    def detached(self, table):
        self.client.command(f"DETACH TABLE `{table}` SYNC")
        try:
            yield
        finally:
            self.client.command(f"ATTACH TABLE `{table}`")

    def totals(self):
        return {table: self.client.command(f"SELECT sum(listen_count) FROM {table}_live") for table in COUNTS}

    def stored_totals(self):
        """Sums of the count tables, including users hidden by a pending history deletion."""
        return {name: self.client.command(f"SELECT sum(listen_count) FROM {name}_counts FINAL")
                for name in stats.COUNTS}


class LiveListenStatsTest(LiveStatsTestMixin, IngestionTestCase):
    def setUp(self):
        super().setUp()
        stats.ensure_stats(self.client)
        add_genre(self.client)
        self.row = dict(live_listen(), recording_mbid=RECORDING)

    def test_maintenance_counts_what_changed_since_its_previous_run(self):
        storage.insert_listens(self.client, [self.row])
        storage.insert_deletions(self.client, [dict(self.row, kind="delete_history", user_id=19)])
        self.assertEqual(self.client.command("SELECT count() FROM hourly_listen_counts_live"), 0)
        # The query worker runs the job that cron queues.
        self.assertIsNone(functions["clickhouse.maintain_live_stats"]())
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 1))
        self.assertEqual(self.client.command("SELECT count() FROM listen_stat_pending_history"), 0)
        notified = self.client.command("SELECT count() FROM user_listen_ingestions_live")
        # Events stored before the previous run and outside its overlap are not read again.
        self.client.command(f"ALTER TABLE {changes.EVENTS} UPDATE inserted_at = now() - INTERVAL "
                            f"{stats.OVERLAP + 3600} SECOND WHERE true", settings={"mutations_sync": 2})
        stats.maintain(self.client)
        self.assertEqual(self.client.command("SELECT count() FROM user_listen_ingestions_live"), notified)

    def test_stats_count_the_surviving_listen_once(self):
        self.assertNotIn("clickhouse.import_full_dump", functions)
        self.assertNotIn("clickhouse.import_incremental_dump", functions)
        self.insert_listens([self.row])
        self.insert_listens([self.row, self.row])
        changes.store_listens(self.client, [backfilled(dict(self.row, artist_name="Backfill"))], backfilled=True)
        stats.maintain(self.client)
        self.assertEqual(self.client.query("SELECT artist_name, toUnixTimestamp64Micro(listened_at) "
                                           "FROM effective_listens").result_rows, [("Artist", self.row["listened_at_us"])])

        stats_names = ("daily_activity", "listening_activity", "artists", "recordings", "release_groups")
        for stat in stats_names:
            with self.subTest(stat=stat):
                _, batch, _ = functions["clickhouse." + stat](["all_time"])
                report, = batch["data"]
                self.assertEqual(sum(r["listen_count"] for r in report["data"]), 1)

        deletion = dict(self.row, kind="delete", event_id=72)
        self.insert_deletions([deletion])
        self.insert_listens([self.row])
        self.assertEqual(self.client.command("SELECT count() FROM effective_listens"), 0)
        for stat in stats_names:
            with self.subTest(stat=stat):
                batch, = functions["clickhouse." + stat](["all_time"], incremental=True)
                self.assertEqual(batch["data"], [{"user_id": 18, "removed": True}])

        # PostgreSQL accepts a resubmission of a deleted listen with a new creation time.
        newer = dict(self.row, event_id=73, created_us=self.row["created_us"] + 1)
        self.insert_listens([newer])
        self.insert_deletions([deletion])
        self.assertEqual(self.client.command("SELECT toUnixTimestamp64Micro(created) FROM effective_listens"),
                         newer["created_us"])
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 1))

    def test_history_cutoff_hides_counts_until_it_is_applied(self):
        self.insert_listens([self.row, dict(self.row, event_id=74, user_id=19)])
        cutoff = dict(self.row, kind="delete_history", event_id=72)
        with self.detached("listen_stat_artists_counts"), self.assertRaisesRegex(DatabaseError, "UNKNOWN_TABLE"):
            self.insert_deletions([cutoff])
        self.assertEqual(self.client.query("SELECT user_id FROM hourly_listen_counts_live").result_rows, [(19,)])
        self.insert_listens([self.row])
        self.insert_deletions([cutoff])
        self.assertEqual(self.client.query("SELECT user_id FROM effective_listens").result_rows, [(19,)])
        self.assertEqual(self.client.query("SELECT DISTINCT user_id FROM hourly_listen_counts_live").result_rows,
                         [(19,)])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 1))

    def test_listen_redelivered_after_its_history_deletion_stays_uncounted(self):
        self.insert_listens([self.row])
        self.insert_deletions([dict(self.row, kind="delete_history")])
        self.insert_listens([self.row])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 0))
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 0))

    def test_notifications_classify_only_new_arrivals_on_a_day(self):
        self.insert_listens([self.row])
        self.age_events()
        set_import_state(self.client, STATS_EPOCH, 1)
        first = dict(self.row, created_us=self.row["created_us"] + 1, recording_msid=str(uuid4()))
        second = dict(first, created_us=first["created_us"] + 1, recording_msid=str(uuid4()))
        self.insert_listens([second, first])

        def notification():
            return self.client.query("""
                SELECT earliest_created_us, force_recount FROM user_listen_ingestions_live FINAL
                 WHERE epoch = 1
            """).result_rows

        self.assertEqual(notification(), [(first["created_us"], 0)])
        self.age_events()
        self.insert_deletions([dict(second, kind="delete")])
        self.assertEqual(notification(), [(first["created_us"], 1)])

        self.age_events()
        set_import_state(self.client, STATS_EPOCH, 2)
        self.insert_deletions([dict(second, kind="delete_history")])
        self.assertEqual(self.client.query("SELECT force_recount FROM user_listen_ingestions_live FINAL "
                                           "WHERE epoch = 2").result_rows, [(1,)])

    def test_upgrading_notifications_preserves_older_days_for_recount(self):
        self.client.command("ALTER TABLE user_listen_ingestions_live DROP COLUMN earliest_created_us, "
                            "DROP COLUMN force_recount")
        self.client.command("INSERT INTO user_listen_ingestions_live (epoch, user_id, day) VALUES (1, 18, '2025-01-01')")
        stats.ensure_stats(self.client)
        self.assertEqual(self.client.query("""
            SELECT epoch, user_id, earliest_created_us, force_recount FROM user_listen_ingestions_live FINAL
        """).result_rows, [(1, 18, changes.NO_CUTOFF, 1)])

    def test_history_notification_is_retried_without_new_listens(self):
        activity = functions["clickhouse.daily_activity"]
        self.insert_listens([self.row])
        self.age_events()  # The ordinary day recount won't pick up this listen again.
        _, batch, _ = activity(["all_time"])
        self.assertEqual(batch["data"][0]["user_id"], self.row["user_id"])

        with self.detached("user_listen_ingestions_live"), self.assertRaisesRegex(DatabaseError, "UNKNOWN_TABLE"):
            self.insert_deletions([dict(self.row, kind="delete_history")])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 0))
        self.assertEqual(self.client.command("SELECT count() FROM listen_stat_pending_history"), 1)

        stats.maintain(self.client)
        self.assertEqual(self.client.command("SELECT count() FROM listen_stat_pending_history"), 0)
        batch, = activity(["all_time"], incremental=True)
        self.assertEqual(batch["data"], [{"user_id": self.row["user_id"], "removed": True}])

    def test_corrected_metadata_and_shared_release_group(self):
        artist, edition, reissue, group = [uuid4() for _ in range(4)]
        self.client.insert("artist_metadata_cache", [(123, artist, "Canonical artist")])
        self.client.insert("release_metadata_cache", [(edition, group), (reissue, group)],
                           column_names=["release_mbid", "release_group_mbid"])
        self.client.insert("release_group_metadata_cache", [
            (group, "Canonical album", "Canonical artist", [artist], [("Canonical artist", "", artist)], 12345, reissue)
        ], column_names=["release_group_mbid", "title", "artist_credit_name", "artist_credit_mbids", "artists",
                         "caa_id", "caa_release_mbid"])
        # Maintenance rebuilds the lookup after the caches change.
        stats.maintain(self.client)
        self.assertEqual(self.client.command("SELECT count() FROM release_group_lookup_live"), 2)
        first = dict(self.row, artist_credit_mbids=[str(artist)], release_mbid=str(edition))
        second = dict(first, event_id=72, recording_msid=str(uuid4()), release_mbid=str(reissue))
        # The user deleted an unmatched listen and submitted it again, now matched.
        older = dict(first, event_id=70, created_us=first["created_us"] - 1, artist_credit_mbids=[])
        self.insert_listens([older])
        self.insert_deletions([dict(older, kind="delete")])
        self.insert_listens([first, second])
        # Stats read the labels stored when the days were counted, not the caches.
        for cache in ("artist_metadata_cache", "release_metadata_cache", "release_group_metadata_cache"):
            self.client.command(f"TRUNCATE TABLE {cache}")
        for stat, field, expected in (("artists", "artist_name", "Canonical artist"),
                                      ("release_groups", "release_group_name", "Canonical album")):
            with self.subTest(stat=stat):
                _, batch, _ = functions["clickhouse." + stat](["all_time"])
                entity, = batch["data"][0]["data"]
                self.assertEqual((entity[field], entity["listen_count"]), (expected, 2))
                if stat == "release_groups":
                    self.assertEqual((entity["release_group_mbid"], entity["artist_mbids"], entity["caa_id"],
                                      entity["caa_release_mbid"]), (str(group), [str(artist)], 12345, str(reissue)))
                    self.assertEqual(entity["artists"][0]["artist_credit_name"], "Canonical artist")

    def test_recordings_store_cache_fields_when_counted(self):
        recording, release, artist = uuid4(), uuid4(), uuid4()
        credits = [("Canonical artist", "", artist)]
        self.client.insert("recording_artist_cache", [(recording, [artist], credits)])
        self.client.insert("release_metadata_cache", [(release, uuid4(), 12345, release)],
                           column_names=["release_mbid", "release_group_mbid", "caa_id", "caa_release_mbid"])
        matched = dict(self.row, recording_mbid=str(recording), release_mbid=str(release))
        unmatched = dict(self.row, recording_msid=str(uuid4()), recording_name="Other track")
        self.insert_listens([matched, unmatched])
        _, batch, _ = functions["clickhouse.recordings"](["all_time"])
        fields = {entity["track_name"]: (entity["artists"], entity["caa_id"], entity["caa_release_mbid"])
                  for entity in batch["data"][0]["data"]}
        self.assertEqual(fields, {
            "Track": ([{"artist_credit_name": "Canonical artist", "join_phrase": "", "artist_mbid": str(artist)}],
                      12345, str(release)),
            "Other track": (None, None, None),
        })

    def test_rankings_use_counted_listen_labels_after_a_concurrent_correction(self):
        self.insert_listens([self.row])
        artists = functions["clickhouse.artists"](["all_time"])
        groups = functions["clickhouse.release_groups"](["all_time"])
        self.addCleanup(artists.close)
        self.addCleanup(groups.close)
        self.assertEqual(next(artists)["type"], "clk_artists_start")
        self.assertEqual(next(groups)["type"], "clk_release_groups_start")

        updated = dict(self.row, created_us=self.row["created_us"] + 1,
                       artist_name="New artist", release_name="New album")
        self.insert_deletions([dict(self.row, kind="delete")])
        self.insert_listens([updated])
        artist_batch, _ = artists
        group_batch, _ = groups
        self.assertEqual(artist_batch["data"][0]["data"],
                         [{"artist_name": "New artist", "artist_mbid": None, "listen_count": 1}])
        group, = group_batch["data"][0]["data"]
        self.assertEqual((group["release_group_name"], group["artist_name"], group["release_group_mbid"],
                          group["listen_count"]), ("New album", "New artist", None, 1))

    def test_retry_after_a_failed_write_counts_the_listen(self):
        with self.detached(changes.EVENTS), self.assertRaisesRegex(DatabaseError, "UNKNOWN_TABLE"):
            self.insert_listens([self.row])
        self.assertEqual(self.client.command("SELECT count() FROM effective_listens"), 0)
        self.assertEqual(self.client.command("SELECT count() FROM hourly_listen_counts_live"), 0)
        self.insert_listens([self.row])
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 1))

    def test_next_run_repairs_a_failed_recount(self):
        with self.detached("listen_stat_artists_counts"), self.assertRaisesRegex(DatabaseError, "UNKNOWN_TABLE"):
            self.insert_listens([self.row])
        self.assertEqual(self.client.command("SELECT count() FROM effective_listens"), 1)
        self.assertEqual(self.client.command("SELECT count() FROM user_listen_ingestions_live"), 0)
        self.assertEqual(self.client.command(f"SELECT count() FROM {stats.RECOMPUTED}"), 1)
        stats.maintain(self.client)
        self.assertEqual(self.client.command(f"SELECT count() FROM {stats.RECOMPUTED}"), 0)
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 1))
        self.assertEqual(self.client.query("SELECT DISTINCT user_id, toUnixTimestamp64Milli(last_created) "
                                           "FROM user_listen_ingestions_live").result_rows,
                         [(self.row["user_id"], self.row["created_us"] // 1000)])
        # A redelivery stores the listen again but does not count it twice.
        self.insert_listens([self.row])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 1))

    def test_next_run_repairs_a_failed_deletion_recount(self):
        self.insert_listens([self.row])
        deletion = dict(self.row, kind="delete")
        with self.detached("listen_stat_artists_counts"), self.assertRaisesRegex(DatabaseError, "UNKNOWN_TABLE"):
            self.insert_deletions([deletion])
        self.assertEqual(self.client.command("SELECT sum(listen_count) FROM listen_stat_artists_counts FINAL"), 1)
        self.insert_deletions([deletion])
        self.insert_deletions([deletion])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 0))

    def test_deletion_before_its_listen_prevents_counting(self):
        self.insert_deletions([dict(self.row, kind="delete")])
        self.insert_listens([self.row])
        self.insert_deletions([dict(self.row, kind="delete")])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 0))
        self.assertEqual(self.client.command(f"SELECT count() FROM {changes.EVENTS} FINAL"), 0)

    def test_incremental_refresh_after_maintenance(self):
        activity = functions["clickhouse.daily_activity"]
        for kind in ("listen", "delete_history"):
            with self.subTest(kind=kind):
                list(activity(["all_time"]))
                epoch = get_import_state(self.client, STATS_EPOCH)
                if kind == "listen":
                    self.insert_listens([self.row])
                else:
                    self.insert_deletions([dict(self.row, kind=kind)])
                self.assertEqual(self.client.query("""
                    SELECT DISTINCT epoch FROM user_listen_ingestions_live
                     WHERE epoch >= {start:UInt64} ORDER BY epoch
                """, parameters={"start": epoch}).result_rows, [(epoch,)])
                batch, = activity(["all_time"], incremental=True)
                report, = batch["data"]
                self.assertEqual(report["user_id"], self.row["user_id"])
                if kind == "listen":
                    self.assertEqual(sum(r["listen_count"] for r in report["data"]), 1)
                else:
                    self.assertTrue(report["removed"])
                self.assertEqual(list(activity(["all_time"], incremental=True)), [])

    def test_deletion_recounts_the_day_after_the_event_store_merges(self):
        self.insert_listens([self.row])
        corrected = dict(self.row, created_us=self.row["created_us"] + 1, artist_name="New artist",
                         release_name="New release", recording_name="New recording")
        # Both instances count until the older one is deleted.
        self.insert_listens([corrected])
        self.client.command(f"OPTIMIZE TABLE {changes.EVENTS} FINAL")
        self.insert_deletions([dict(self.row, kind="delete")])
        for stat, field, expected in (("artists", "artist_name", "New artist"),
                                      ("release_groups", "release_group_name", "New release"),
                                      ("recordings", "track_name", "New recording")):
            _, batch, _ = functions["clickhouse." + stat](["all_time"])
            entity, = batch["data"][0]["data"]
            self.assertEqual((entity[field], entity["listen_count"]), (expected, 1))

    def test_remapped_replay_replaces_the_counted_payload(self):
        self.insert_listens([self.row])
        self.insert_listens([dict(self.row, artist_name="Remapped")])
        _, batch, _ = functions["clickhouse.artists"](["all_time"])
        self.assertEqual(batch["data"][0]["data"], [{"artist_name": "Remapped", "artist_mbid": None, "listen_count": 1}])
        self.insert_deletions([dict(self.row, kind="delete")])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 0))

    def test_credit_rollup_tracks_each_artist(self):
        first, second = uuid4(), uuid4()
        self.client.insert("artist_metadata_cache", [(1, first, "First"), (2, second, "Second")])
        together = dict(self.row, artist_credit_mbids=[str(first), str(second)])
        solo = dict(self.row, recording_msid=str(uuid4()), artist_credit_mbids=[str(first)])
        self.insert_listens([together, solo])

        def counts():
            return self.client.query("""
                SELECT m.display_name, sum(c.listen_count) FROM user_artist_stats_daily_live AS c
                  INNER JOIN (SELECT artist_id, min(display_name) AS display_name FROM artist_metadata_live
                               GROUP BY artist_id) AS m USING (artist_id)
                 GROUP BY m.display_name ORDER BY m.display_name
            """).result_rows

        self.assertEqual(counts(), [("First", 2), ("Second", 1)])
        self.insert_deletions([dict(together, kind="delete")])
        self.assertEqual(counts(), [("First", 1)])

    def test_counts_preserve_utc_days_beyond_uint32_seconds(self):
        day = 52_000
        row = dict(self.row, listened_at_us=day * storage.MICROS_PER_DAY, created_us=-1999)
        self.insert_listens([row])
        for table in COUNTS:
            with self.subTest(table=table):
                self.assertEqual(self.client.query(f"SELECT day, listen_count FROM {table}_live").result_rows,
                                 [(date(1970, 1, 1) + timedelta(days=day), 1)])
        self.assertEqual(self.client.command("SELECT toUnixTimestamp64Milli(last_created) FROM user_listen_ingestions_live"), -1)

    def age_events(self):
        """Move every stored row of the event store past the redelivery window."""
        self.client.command(f"ALTER TABLE {changes.EVENTS} UPDATE inserted_at = now() - INTERVAL "
                            f"{changes.REDELIVERY_WINDOW + 1} DAY WHERE true", settings={"mutations_sync": 2})

    def test_trim_removes_listens_deleted_before_the_redelivery_window(self):
        deleted, kept = self.row, dict(self.row, recording_msid=str(uuid4()))
        self.insert_listens([deleted, kept])
        self.insert_deletions([dict(deleted, kind="delete")])
        self.age_events()
        recent = dict(self.row, recording_msid=str(uuid4()))
        self.insert_listens([recent])
        self.insert_deletions([dict(recent, kind="delete")])

        # The query worker runs the job that cron queues.
        self.assertIsNone(functions["clickhouse.trim_live_stats"]())
        stored = self.client.query(f"SELECT DISTINCT recording_msid FROM {changes.EVENTS}").result_rows
        self.assertCountEqual([str(msid) for (msid,) in stored], [kept["recording_msid"], recent["recording_msid"]])
        self.assertEqual(self.client.command(f"SELECT count() FROM {changes.EVENTS} FINAL"), 1)
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 1))

    def test_trim_keeps_notifications_from_the_oldest_stats_epoch(self):
        activity = functions["clickhouse.daily_activity"]
        self.insert_listens([self.row])
        list(activity(["all_time"]))
        newer = dict(self.row, recording_msid=str(uuid4()))
        self.insert_listens([newer])
        published = self.client.command("SELECT min(epoch) FROM stats_publications FINAL")

        changes.trim(self.client)
        self.assertEqual(self.client.query("SELECT DISTINCT epoch FROM user_listen_ingestions_live").result_rows,
                         [(published,)])
        batch, = activity(["all_time"], incremental=True)
        report, = batch["data"]
        self.assertEqual(sum(r["listen_count"] for r in report["data"]), 2)


class ExistingLiveStatsTest(LiveStatsTestMixin, ClickHouseTestCase):
    def initialize_schema(self, client):
        client.command(storage.CREATE_USER_HISTORY)

    def test_upgrade_from_hourly_counts_rebuilds_entity_stats(self):
        self.client.command(CREATE_IMPORT_STATE)
        set_import_state(self.client, SCHEMA_VERSION, 1)
        changes.create_change_tables(self.client)
        add_genre(self.client)
        storage.insert_listens(self.client, [dict(live_listen(), recording_mbid=RECORDING)])
        self.client.command(f"""
            CREATE TABLE listen_stat_hours_counts ({stats.HOURLY_COUNTS.columns}, version UInt64, deleted UInt8)
            ENGINE = ReplacingMergeTree(version, deleted) ORDER BY (user_id, day, hour)
        """)
        self.client.command("CREATE VIEW hourly_listen_counts_live AS "
                            "SELECT user_id, day, hour, listen_count FROM listen_stat_hours_counts FINAL")
        with self.assertRaisesRegex(RuntimeError, "Live stats tables are not installed"):
            list(functions["clickhouse.artists"](["all_time"]))

        stats.ensure_stats(self.client)
        self.assertEqual(get_import_state(self.client, SCHEMA_VERSION), CURRENT_VERSION)
        self.assertEqual(self.totals(), dict.fromkeys(COUNTS, 1))
        _, batch, _ = functions["clickhouse.artists"](["all_time"])
        self.assertEqual(batch["data"][0]["data"], [{"artist_name": "Artist", "artist_mbid": None, "listen_count": 1}])

    def test_failed_migration_can_be_retried(self):
        self.client.command("CREATE TABLE listen_stat_history_applied (wrong_column UInt8) "
                            "ENGINE = MergeTree ORDER BY tuple()")
        with self.assertRaises(DatabaseError):
            stats.ensure_stats(self.client)
        self.assertEqual(get_import_state(self.client, SCHEMA_VERSION), 0)
        self.client.command("DROP TABLE listen_stat_history_applied")
        stats.ensure_stats(self.client)
        self.assertEqual(get_import_state(self.client, SCHEMA_VERSION), CURRENT_VERSION)

    def test_installation_counts_stored_listens_and_respects_existing_cutoffs(self):
        self.client.command("INSERT INTO deleted_user_history_live VALUES (7, '2024-01-03')")
        self.client.command("CREATE VIEW hourly_listen_counts_live AS SELECT 0 AS old_count")
        cutoff = self.client.command("SELECT toUnixTimestamp64Micro(max_created) FROM deleted_user_history_live")
        row = live_listen()
        add_genre(self.client)
        changes.create_change_tables(self.client)
        # User 65537 is in the second partition, which the installation counts separately.
        other_partition = changes.USERS_PER_PARTITION + 1
        changes.store_listens(self.client, [
            (user, row["listened_at_us"], UUID(str(uuid4())), created, "Artist", None, "Album", None, "Track",
             UUID(RECORDING), [])
            for user, created in ((7, cutoff), (7, cutoff + 1), (8, cutoff), (other_partition, cutoff))
        ])

        stats.ensure_stats(self.client)
        self.assertEqual(self.client.command("SELECT count() FROM listen_stat_pending_history"), 0)
        self.assertEqual(self.client.query("SELECT user_id, sum(listen_count) FROM hourly_listen_counts_live "
                                           "GROUP BY user_id ORDER BY user_id").result_rows,
                         [(7, 1), (8, 1), (other_partition, 1)])
        self.assertEqual(self.stored_totals(), dict.fromkeys(stats.COUNTS, 3))
        self.assertEqual(self.client.command(f"SELECT count() FROM {stats.RECOMPUTED}"), 0)
        # A later history deletion of user 7 hides the remaining listen.
        self.insert_deletions([dict(row, user_id=7, kind="delete_history", created_us=cutoff + 1)])
        self.assertEqual(self.client.query("SELECT DISTINCT user_id FROM hourly_listen_counts_live "
                                           "ORDER BY user_id").result_rows, [(8,), (other_partition,)])
