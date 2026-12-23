from unittest.mock import patch
from uuid import UUID

from freezegun import freeze_time

from listenbrainz.clickhouse.ingestion import changes, stats
from listenbrainz.clickhouse.query_worker.listens.import_state import get_import_state, set_import_state
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.db import couchdb


ROCK, ROCK_AND_POP, UNTAGGED = (UUID(int=i + 1) for i in range(3))
GENRE_COLUMNS = ["recording_mbid", "genre", "genre_count"]


class GenreTestCase(ActivityTestCase):
    query_name = "clickhouse.genre_activity"

    def setUp(self):
        super().setUp()
        # The installation found the genre cache empty, as before the first metadata cache update, so genre
        # activity waits for a backfill.
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 0)
        self.client.insert("recording_genre_cache", [(ROCK, "rock", 3), (ROCK_AND_POP, "rock", 1),
                                                     (ROCK_AND_POP, "pop", 2)], column_names=GENRE_COLUMNS)
        self.backfill()

    def backfill(self):
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            stats.backfill_genre_counts()

    def listen(self, user_id, recording, listened_at, count=1):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, recording_name, recording_mbid)
            SELECT {user_id:UInt32}, toDateTime64({listened_at:String}, 3), 'Artist', 'Track',
                   {recording:Nullable(UUID)}
              FROM numbers({count:UInt32})
        """, parameters={"user_id": user_id, "recording": recording, "listened_at": listened_at, "count": count})

    def genres(self, user_id, range_="all_time"):
        doc = couchdb.fetch_clickhouse_stats(f"clickhouse_genre_activity_{range_}_", user_id)
        return None if doc is None else doc["data"]

    def stored_genres(self):
        return self.client.query(f"""
            SELECT user_id, genre, sum(listen_count) FROM {stats.GENRE_COUNTS}_counts FINAL
             GROUP BY user_id, genre ORDER BY user_id, genre
        """).result_rows


@freeze_time("2024-02-10 12:00")
class GenreActivityTestCase(GenreTestCase):
    def test_listens_by_genre_and_utc_hour(self):
        self.listen(1, ROCK, "2024-02-06 09:59:59", 2)
        self.listen(1, ROCK_AND_POP, "2024-02-06 10:00:00")
        self.listen(1, UNTAGGED, "2024-02-06 10:00:00")
        self.listen(1, None, "2024-02-06 10:00:00")
        self.listen(1, ROCK, "2024-01-06 10:00:00")
        self.listen(2, UNTAGGED, "2024-02-06 10:00:00")
        self.refresh(["this_month", "all_time"])
        # Spark sorts by genre, hour and count. Each genre of a recording counts its listens.
        self.assertEqual(self.genres(1, "this_month"), [
            {"genre": "pop", "hour": 10, "listen_count": 1},
            {"genre": "rock", "hour": 9, "listen_count": 2}, {"genre": "rock", "hour": 10, "listen_count": 1},
        ])
        self.assertEqual(self.genres(1), [
            {"genre": "pop", "hour": 10, "listen_count": 1},
            {"genre": "rock", "hour": 9, "listen_count": 2}, {"genre": "rock", "hour": 10, "listen_count": 2},
        ])
        # As in Spark, a user without a listen to a recording with a genre has no genre activity.
        self.assertIsNone(self.genres(2))

    def test_only_the_top_genres_of_each_hour_are_kept(self):
        recordings = [UUID(int=100 + i) for i in range(12)]
        self.client.insert("recording_genre_cache", [(recording, f"genre {i:02}", 1)
                                                     for i, recording in enumerate(recordings)],
                           column_names=GENRE_COLUMNS)
        # Genre i has i + 1 listens at 08:00, except genre 01, which ties with genre 02 for the 10th place
        # and wins it on its name. Every genre has one listen at 09:00, where genre 00 to 09 win on their names.
        for i, recording in enumerate(recordings):
            self.listen(1, recording, "2024-02-06 08:00:00", 3 if i == 1 else i + 1)
            self.listen(1, recording, "2024-02-06 09:00:00")
        self.refresh(["all_time"])
        data = self.genres(1)
        self.assertEqual([e["genre"] for e in data if e["hour"] == 8],
                         ["genre 01"] + [f"genre {i:02}" for i in range(3, 12)])
        self.assertEqual([e["genre"] for e in data if e["hour"] == 9], [f"genre {i:02}" for i in range(10)])

    def test_incremental_refresh_clears_activity_without_genres(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.listen(1, UNTAGGED, "2024-02-06 10:00:00")
        self.refresh(["all_time"])
        self.assertEqual(self.genres(1), [{"genre": "rock", "hour": 10, "listen_count": 1}])
        self.delete_listens(f"user_id = 1 AND recording_mbid = '{ROCK}'")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual(batch["data"], [{"user_id": 1, "removed": True}])
        self.assertIsNone(self.genres(1))


@freeze_time("2024-02-10 12:00")
class GenreBackfillTestCase(GenreTestCase):
    """An installation that predates the genre counts, which backfill_genre_counts then fills."""

    def remove_genre_counts(self):
        """Drop the genre counts, as if the installation predated them."""
        self.client.command(f"DROP VIEW {stats.HOURLY_GENRE_COUNTS.name}_live")
        self.client.command(f"DROP TABLE {stats.GENRE_COUNTS}_counts SYNC SETTINGS max_table_size_to_drop = 0")

    def recount_stored_listens(self):
        """Run maintenance as if every stored listen had just arrived."""
        self.client.command(f"ALTER TABLE {changes.EVENTS} UPDATE inserted_at = now() WHERE true",
                            settings={"mutations_sync": 2})
        self.store_listens()

    def test_backfill_counts_the_listens_stored_before_the_genre_counts(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.listen(65537, ROCK, "2024-02-06 10:00:00")
        self.store_listens()
        self.remove_genre_counts()
        # The next maintenance run creates the genre counts, which wait for a backfill, and counts only the days
        # it recounts.
        self.listen(1, ROCK_AND_POP, "2024-02-07 11:00:00")
        self.assertEqual(self.refresh(["all_time"]), [])
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 0)
        self.assertEqual(self.stored_genres(), [(1, "pop", 1), (1, "rock", 1)])

        self.backfill()
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 1)
        self.refresh(["all_time"])
        self.assertEqual(self.genres(1), [
            {"genre": "pop", "hour": 11, "listen_count": 1},
            {"genre": "rock", "hour": 10, "listen_count": 1}, {"genre": "rock", "hour": 11, "listen_count": 1},
        ])
        self.assertEqual(self.genres(65537), [{"genre": "rock", "hour": 10, "listen_count": 1}])
        # A completed backfill does nothing.
        with patch.object(stats, "_recompute") as recompute:
            self.backfill()
            recompute.assert_not_called()

    def test_backfill_resumes_after_the_last_finished_partition(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.listen(65537, ROCK, "2024-02-06 10:00:00")
        self.store_listens()
        self.remove_genre_counts()
        self.store_listens()
        set_import_state(self.client, stats.GENRE_BACKFILL_PROGRESS, 1)
        self.backfill()
        self.refresh(["all_time"])
        self.assertIsNone(self.genres(1))
        self.assertEqual(self.genres(65537), [{"genre": "rock", "hour": 10, "listen_count": 1}])
        # A completed backfill starts over the next time it is needed.
        self.assertEqual(get_import_state(self.client, stats.GENRE_BACKFILL_PROGRESS), 0)

    def test_backfill_replaces_genres_recounted_before_it(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.listen(1, ROCK_AND_POP, "2024-02-06 10:00:00")
        self.listen(1, UNTAGGED, "2024-02-06 10:00:00")
        self.store_listens()
        self.remove_genre_counts()
        self.recount_stored_listens()
        self.assertEqual(self.stored_genres(), [(1, "pop", 1), (1, "rock", 2)])
        # Before the backfill, MusicBrainz moves one recording from rock to jazz and a listen is deleted.
        self.client.command("TRUNCATE TABLE recording_genre_cache")
        self.client.insert("recording_genre_cache", [(ROCK, "jazz", 1)], column_names=GENRE_COLUMNS)
        self.delete_listens(f"user_id = 1 AND recording_mbid = '{ROCK_AND_POP}'")
        self.backfill()
        self.assertEqual(self.stored_genres(), [(1, "jazz", 1)])

    def test_recreated_genre_counts_need_a_new_backfill(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.store_listens()
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 1)
        set_import_state(self.client, stats.GENRE_BACKFILL_PROGRESS, 5)
        self.remove_genre_counts()
        self.assertEqual(self.refresh(["all_time"]), [])
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 0)
        self.assertEqual(get_import_state(self.client, stats.GENRE_BACKFILL_PROGRESS), 0)
        self.backfill()
        self.refresh(["all_time"])
        self.assertEqual(self.genres(1), [{"genre": "rock", "hour": 10, "listen_count": 1}])

    def test_maintenance_completes_genre_counts_without_their_view(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.store_listens()
        # An earlier run stopped after creating the table.
        self.client.command(f"DROP VIEW {stats.HOURLY_GENRE_COUNTS.name}_live")
        self.refresh(["all_time"])
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 1)
        self.assertEqual(self.genres(1), [{"genre": "rock", "hour": 10, "listen_count": 1}])

    def test_backfill_waits_for_the_genre_cache(self):
        self.listen(1, ROCK, "2024-02-06 10:00:00")
        self.store_listens()
        self.remove_genre_counts()
        self.client.command("TRUNCATE TABLE recording_genre_cache")
        self.store_listens()
        self.backfill()
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 0)
        self.client.insert("recording_genre_cache", [(ROCK, "rock", 1)], column_names=GENRE_COLUMNS)
        self.backfill()
        self.assertEqual(get_import_state(self.client, stats.GENRE_COUNTS_BACKFILLED), 1)
        self.refresh(["all_time"])
        self.assertEqual(self.genres(1), [{"genre": "rock", "hour": 10, "listen_count": 1}])
