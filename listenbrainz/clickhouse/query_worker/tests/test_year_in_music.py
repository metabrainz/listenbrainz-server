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
