from unittest.mock import patch
from uuid import UUID

import orjson

from listenbrainz.clickhouse import yim_messages as messages
from listenbrainz.clickhouse.ingestion import stats
from listenbrainz.clickhouse.query_worker.metadata_tables import MUSICBRAINZ_TABLES
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ListensTestCase
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db import listens as listens_db


ARTIST, GUEST, TRACK, OTHER, RELEASE, GROUP = (str(UUID(int=i)) for i in range(1, 7))


def deliver(message):
    get_handler(message["type"])(orjson.loads(orjson.dumps(message)))


class YearInMusicTestCase(ListensTestCase):
    def setUp(self):
        super().setUp()
        for table in MUSICBRAINZ_TABLES:
            self.client.command(f"CREATE TABLE IF NOT EXISTS {table.name} ({table.columns}) "
                                f"ENGINE = MergeTree ORDER BY {table.order_by}")

    def reports(self, *stats):
        self.store_listens()
        result = {}
        for message in functions["clickhouse.year_in_music"](2024, stats or None):
            if message["type"] == messages.BATCH:
                for row in message["data"]:
                    result.setdefault(message["stat"], {})[row["user_id"]] = row["data"]
        return result

    def database(self):
        engine = self.create_postgres_database()
        self.enterContext(patch.object(listens_db, "engine", engine))
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE SCHEMA statistics")
        return engine

    def test_invalid_year_and_stats(self):
        for args in [(2001,), ("2024",), (2149,), (2024, []), (2024, ["unknown"])]:
            with self.assertRaises(ValueError):
                list(functions["clickhouse.year_in_music"](*args))

    def test_comparison_merges_reports_and_swaps_only_on_end(self):
        engine = self.database()
        start = {"year": 2024, "type": messages.START}
        batch = {"year": 2024, "type": messages.BATCH, "stat": "total_listen_count"}
        end = {"year": 2024, "type": messages.END}
        deliver(start)
        deliver({**batch, "data": [{"user_id": 1, "data": 3}]})
        deliver(end)

        deliver(start)
        deliver({**batch, "data": [{"user_id": 2, "data": 4}]})
        deliver({**batch, "stat": "day_of_week", "data": [{"user_id": 2, "data": "Monday"}]})
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024").all(),
                             [(1, {"total_listen_count": 3})])
        deliver(end)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024").all(),
                             [(2, {"total_listen_count": 4, "day_of_week": "Monday"})])
            self.assertEqual(conn.exec_driver_sql(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'statistics'"
            ).scalars().all(), ["clickhouse_year_in_music_2024"])

    def test_new_comparison_discards_unfinished_rows(self):
        engine = self.database()
        start = {"year": 2024, "type": messages.START}
        deliver(start)
        deliver({"year": 2024, "type": messages.BATCH, "stat": "total_listen_count",
                 "data": [{"user_id": 1, "data": 3}]})
        deliver(start)
        with engine.connect() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT * FROM statistics.clickhouse_year_in_music_2024_tmp").all(),
                             [])

    def test_year_in_music_reads_existing_counts_without_running_maintenance(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-01-01')")
        self.store_listens()
        self.delete_listens("user_id = 1")

        start, batch, end = functions["clickhouse.year_in_music"](2024, ["total_listen_count"])
        self.assertEqual(start, {"year": 2024, "type": messages.START})
        self.assertEqual(batch, {"year": 2024, "type": messages.BATCH, "stat": "total_listen_count",
                                 "data": [{"user_id": 1, "data": 1}]})
        self.assertEqual(end, {"year": 2024, "type": messages.END})
        self.assertEqual(self.reports("total_listen_count"), {})

    def test_listen_counts_use_surviving_listens_in_the_utc_year(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
            (1, '2023-12-31 23:59:59'), (1, '2024-01-01'), (1, '2024-12-31 23:59:59.999'),
            (1, '2025-01-01'), (2, '2024-01-01'), (3, '2024-01-01')
        """)
        self.store_listens()
        self.delete_listens("user_id = 2")
        self.client.command("INSERT INTO deleted_user_history_live VALUES (3, '2099-01-01')")
        self.assertEqual(self.reports("total_listen_count"), {"total_listen_count": {1: 2}})

    def test_weekday_adds_counts_across_weeks_and_breaks_ties(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at) VALUES
            (1, '2024-01-01'), (1, '2024-01-07'), (1, '2024-01-14'),
            (2, '2024-01-02'), (2, '2024-01-01')
        """)
        self.assertEqual(self.reports("day_of_week"), {"day_of_week": {1: "Sunday", 2: "Monday"}})

    def test_daily_calendar_includes_inactive_days_and_leap_day(self):
        self.client.command("INSERT INTO listens (user_id, listened_at) VALUES (1, '2024-02-29 12:00:00')")
        days = self.reports("listens_per_day")["listens_per_day"][1]
        self.assertEqual(len(days), 366)
        self.assertEqual(days[59], {"from_ts": 1709164800, "to_ts": 1709251199, "time_range": "29 February 2024",
                                    "listen_count": 1})
        self.assertEqual(days[-1]["time_range"], "31 December 2024")
        self.assertEqual(sum(d["listen_count"] for d in days), 1)

    def test_genre_activity_requires_the_backfill_and_groups_by_hour(self):
        self.client.insert("recording_genre_cache", [(TRACK, "rock", 7)])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_mbid) VALUES
            (1, '2024-01-01 09:00:00', '{TRACK}'), (1, '2024-12-31 09:59:59', '{TRACK}'),
            (1, '2025-01-01 10:00:00', '{TRACK}')
        """)
        with self.assertRaisesRegex(RuntimeError, "backfill_genre_counts"):
            self.reports("genre_activity")
        stats.backfill_genre_counts()
        self.assertEqual(self.reports("genre_activity")["genre_activity"][1],
                         [{"genre": "rock", "hour": 9, "listen_count": 2}])

    def test_artist_evolution_keeps_every_credited_artist(self):
        artists = [str(UUID(int=n)) for n in range(1, 22)]
        credits = [{"artist_credit_name": f"Artist {n}", "join_phrase": "", "artist_mbid": mbid}
                   for n, mbid in enumerate(artists)]
        self.client.insert("recording_artist_cache", [(TRACK, artists, credits)])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_mbid) VALUES
            (1, '2024-01-01', '{TRACK}'), (1, '2024-01-02', '{TRACK}'), (1, '2024-02-01', '{TRACK}'),
            (2, '2024-01-01', NULL)
        """)
        data = self.reports("artist_evolution_activity")["artist_evolution_activity"]
        self.assertEqual(list(data), [1])
        self.assertEqual(len(data[1]), 42)
        self.assertEqual(data[1][0], {"time_unit": "January", "artist_name": "Artist 20",
                                      "artist_mbid": artists[-1], "listen_count": 2})
        self.assertEqual(data[1][-1]["time_unit"], "February")

    def test_top_artists_store_the_uncapped_total_with_the_ranking(self):
        engine = self.database()
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name)
            SELECT 1, '2024-01-01', toString(number) FROM numbers(51)
        """)
        self.store_listens()
        for message in functions["clickhouse.year_in_music"](2024, ["top_artists"]):
            deliver(message)
        with engine.connect() as conn:
            data = conn.exec_driver_sql("SELECT data FROM statistics.clickhouse_year_in_music_2024").scalar_one()
        self.assertEqual(len(data["top_artists"]), 50)
        self.assertEqual(data["total_artists_count"], 51)

    def test_artist_map_only_maps_artists_in_the_top_fifty(self):
        self.client.insert("artist_country_cache", [(ARTIST, "A", "GBR"), (GUEST, "B", "CAN")])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            SELECT 1, '2024-01-01', toString(number), [] FROM numbers(49)
            UNION ALL SELECT 1, '2024-01-02', toString(number), [] FROM numbers(49)
            UNION ALL SELECT 1, '2024-01-03', 'A', [toUUID('{ARTIST}')] FROM numbers(2)
            UNION ALL SELECT 1, '2024-01-04', 'B', [toUUID('{GUEST}')]
        """)
        self.assertEqual(self.reports("artist_map")["artist_map"][1], [
            {"country": "GBR", "artist_count": 1, "listen_count": 2,
             "artists": [{"artist_name": "A", "artist_mbid": ARTIST, "listen_count": 2}]}
        ])

    def test_top_recordings_preserve_edition_and_cover_art(self):
        self.client.insert("release_metadata_cache", [(RELEASE, GROUP, 42, RELEASE)],
                           column_names=["release_mbid", "release_group_mbid", "caa_id", "caa_release_mbid"])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_name, artist_name, recording_mbid, release_mbid)
            VALUES (1, '2024-01-01', 'Track', 'A', '{TRACK}', '{RELEASE}'),
                   (1, '2024-01-01', 'track', 'A', '{TRACK}', '{RELEASE}'),
                   (1, '2024-01-01', 'Track', 'A', '{TRACK}', NULL)
        """)
        first, second = self.reports("top_recordings")["top_recordings"][1]
        self.assertEqual((first["listen_count"], first["recording_mbid"], first["caa_id"]), (2, TRACK, 42))
        self.assertIsNone(second["release_mbid"])

    def test_top_release_groups_combine_editions(self):
        self.client.insert("release_metadata_cache", [(RELEASE, GROUP), (OTHER, GROUP)],
                           column_names=["release_mbid", "release_group_mbid"])
        self.client.insert("release_group_metadata_cache", [(GROUP, "Album", 42, RELEASE)],
                           column_names=["release_group_mbid", "title", "caa_id", "caa_release_mbid"])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, release_mbid) VALUES
            (1, '2024-01-01', '{RELEASE}'), (1, '2024-12-31', '{OTHER}')
        """)
        album, = self.reports("top_release_groups")["top_release_groups"][1]
        self.assertEqual((album["listen_count"], album["release_group_mbid"], album["caa_id"]), (2, GROUP, 42))

    def test_listening_time_uses_fractional_seconds_and_length_fallback(self):
        self.client.insert("recording_length_cache", [(TRACK, 123456, 1, False), (OTHER, None, 2, False)])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_mbid) VALUES
            (1, '2024-01-01', '{TRACK}'), (1, '2024-02-01', '{TRACK}'), (1, '2024-01-01', NULL),
            (1, '2024-01-01', '{OTHER}'), (1, '2024-01-01', '{RELEASE}'), (1, '2023-01-01', '{TRACK}')
        """)
        self.assertEqual(self.reports("total_listening_time")["total_listening_time"][1], 786.912)

    def test_release_year_histogram_omits_unknown_years(self):
        self.client.insert("release_metadata_cache", [(RELEASE, 1990), (OTHER, 1799), (TRACK, None)],
                           column_names=["release_mbid", "first_release_date_year"])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, release_mbid) VALUES
            (1, '2024-01-01', '{RELEASE}'), (1, '2024-02-01', '{RELEASE}'),
            (1, '2024-01-01', '{OTHER}'), (2, '2024-01-01', '{TRACK}'), (3, '2024-01-01', NULL)
        """)
        self.assertEqual(self.reports("most_listened_year")["most_listened_year"], {1: {"1990": 2, "1799": 1}})

    def test_top_genres_prioritize_tag_sources_per_recording(self):
        self.client.insert("recording_genre_cache", [(TRACK, "rock", 2)])
        self.client.insert("release_group_genre_cache", [(TRACK, "rock", 12), (TRACK, "jazz", 3)])
        self.client.insert("artist_genre_cache", [(TRACK, "jazz", 8), (OTHER, "rock", 1), (OTHER, "folk", 4)])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_mbid) VALUES
            (1, '2024-01-01', '{TRACK}'), (1, '2024-01-02', '{TRACK}'), (1, '2024-01-03', '{OTHER}')
        """)
        self.assertEqual(self.reports("top_genres")["top_genres"][1], [
            {"genre": "folk", "genre_count": 4, "genre_count_percent": 40.0},
            {"genre": "rock", "genre_count": 3, "genre_count_percent": 30.0},
            {"genre": "jazz", "genre_count": 3, "genre_count_percent": 30.0},
        ])

    def test_new_releases_limit_per_artist_and_deduplicate_collaborations(self):
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_credit_mbids)
            VALUES (1, '2024-01-01', ['{ARTIST}', '{GUEST}'])
        """)
        releases = [(str(UUID(int=100 + n)), f"Single {n}", [ARTIST], 2024, "Single") for n in range(5)]
        releases.extend([(GROUP, "Collaboration", [ARTIST, GUEST], 2024, "Album"),
                         (OTHER, "Old", [GUEST], 2023, "Album")])
        self.client.insert("release_group_metadata_cache", releases, column_names=[
            "release_group_mbid", "title", "artist_credit_mbids", "first_release_date_year", "primary_type"])
        result = self.reports("new_releases_of_top_artists")["new_releases_of_top_artists"][1]
        self.assertCountEqual([r["title"] for r in result], ["Collaboration", "Single 0", "Single 1",
                                                            "Single 2", "Single 3"])

    def test_new_artists_split_collaborations_and_check_history_by_mbid(self):
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (1, '2001-01-01', 'B', ['{GUEST}']), (1, '2002-01-01', 'A', ['{ARTIST}']),
            (1, '2024-01-01', 'A & B', ['{ARTIST}', '{GUEST}']), (1, '2024-02-01', 'B', ['{GUEST}']),
            (1, '2024-01-01', 'Unknown', []), (2, '2024-01-01', 'A & B', ['{ARTIST}', '{GUEST}']),
            (3, '2023-01-01', 'A', ['{ARTIST}']), (3, '2024-01-01', 'A', ['{ARTIST}'])
        """)
        stat = "total_new_artists_discovered"
        self.assertEqual(self.reports(stat)[stat], {1: 1, 2: 2})
