import json
from unittest.mock import patch
from uuid import UUID

import pyarrow.parquet as pq
from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.artist_evolution_activity import artist_evolution_activity
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase, ListensTestCase, TEST_DATA_PATH
from listenbrainz.db import couchdb


SOLO, DUET, UNCREDITED = (UUID(int=i + 1) for i in range(3))
SINGER, GUEST = (str(UUID(int=i + 101)) for i in range(2))


class ArtistEvolutionSparkTestCase(ListensTestCase):
    def test_spark_fixture_listens_match_spark_results(self):
        self.client.insert_arrow("recording_artist_cache", pq.read_table(TEST_DATA_PATH / "recording_artist.parquet"))
        self.load_spark_listens()
        self.store_listens()
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            batch, = (m for m in artist_evolution_activity(["all_time"])
                      if m["type"] == "clk_artist_evolution_activity")
        expected = json.loads((TEST_DATA_PATH / "user_artist_evolution_activity_all_time.json").read_text())
        self.assertEqual(batch["data"], expected[0]["data"])


class ArtistEvolutionTestCase(ActivityTestCase):
    query_name = "clickhouse.artist_evolution_activity"

    def setUp(self):
        super().setUp()

        def credit(name, mbid, join=""):
            return {"artist_credit_name": name, "artist_mbid": mbid, "join_phrase": join}

        self.client.insert("recording_artist_cache", [
            (SOLO, [UUID(SINGER)], [credit("Singer", SINGER)]),
            (DUET, [UUID(SINGER), UUID(GUEST)], [credit("The Singer", SINGER, " & "), credit("Guest", GUEST)]),
        ], column_names=["recording_mbid", "artist_mbids", "artists"])

    def listen(self, user_id, recording, listened_at, count=1):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, recording_name, recording_mbid)
            SELECT {user_id:UInt32}, toDateTime64({listened_at:String}, 3) + number, 'Submitted', 'Track',
                   {recording:Nullable(UUID)}
              FROM numbers({count:UInt32})
        """, parameters={"user_id": user_id, "recording": recording, "listened_at": listened_at, "count": count})

    def evolution(self, user_id, range_):
        doc = couchdb.fetch_clickhouse_stats(f"clickhouse_artist_evolution_activity_{range_}_", user_id)
        return None if doc is None else doc["data"]

    @freeze_time("2024-02-10 12:00")
    def test_time_units_and_credit_names(self):
        self.listen(1, SOLO, "2024-02-05 23:59:59", 2)  # Monday, until 2024-02-06 00:00:00 UTC (Tuesday).
        self.listen(1, DUET, "2024-02-06 12:00:00")
        self.listen(1, UNCREDITED, "2024-02-06 12:00:00")
        self.listen(1, None, "2024-02-06 12:00:00")
        self.listen(1, SOLO, "2023-03-01 12:00:00")
        self.listen(2, UNCREDITED, "2024-02-06 12:00:00")
        self.refresh(["this_week", "this_month", "this_year", "all_time"])

        def entry(unit, mbid, name, listens):
            return {"time_unit": unit, "artist_mbid": mbid, "artist_name": name, "listen_count": listens}

        # Spark sorts by time unit, MBID, name and count, all descending. Each credited name counts on its own.
        self.assertEqual(self.evolution(1, "this_week"), [
            entry("Tuesday", GUEST, "Guest", 1), entry("Tuesday", SINGER, "The Singer", 1),
            entry("Tuesday", SINGER, "Singer", 1), entry("Monday", SINGER, "Singer", 1),
        ])
        self.assertEqual(self.evolution(1, "this_month"), [
            entry(6, GUEST, "Guest", 1), entry(6, SINGER, "The Singer", 1), entry(6, SINGER, "Singer", 1),
            entry(5, SINGER, "Singer", 1),
        ])
        self.assertEqual(self.evolution(1, "this_year"), [
            entry("February", GUEST, "Guest", 1), entry("February", SINGER, "The Singer", 1),
            entry("February", SINGER, "Singer", 2),
        ])
        self.assertEqual(self.evolution(1, "all_time"), [
            entry(2024, GUEST, "Guest", 1), entry(2024, SINGER, "The Singer", 1), entry(2024, SINGER, "Singer", 2),
            entry(2023, SINGER, "Singer", 1),
        ])
        # As in Spark, a user without a listen to a credited recording has no artist evolution.
        self.assertIsNone(self.evolution(2, "all_time"))

    @freeze_time("2024-02-10 12:00")
    def test_only_the_top_artists_are_kept(self):
        artists = [(UUID(int=1000 + i), str(UUID(int=2000 + i)), f"Artist {i:02}") for i in range(22)]
        self.client.insert("recording_artist_cache", [
            (recording, [UUID(mbid)], [{"artist_credit_name": name, "artist_mbid": mbid, "join_phrase": ""}])
            for recording, mbid, name in artists
        ], column_names=["recording_mbid", "artist_mbids", "artists"])
        # Artist i has i + 1 listens, except artist 02, which ties with artist 01 for the 20th place and wins it
        # on its name. Each artist has one listen in 2023 and the rest in 2024.
        for i, (recording, _, _) in enumerate(artists):
            total = 2 if i == 2 else i + 1
            self.listen(1, recording, "2023-01-01 00:00:00")
            self.listen(1, recording, "2024-01-01 00:00:00", total - 1)
        self.refresh(["all_time"])
        data = self.evolution(1, "all_time")
        self.assertEqual({e["artist_name"] for e in data}, {f"Artist {i:02}" for i in range(2, 22)})
        self.assertEqual(len(data), 40)

    @freeze_time("2024-02-10 12:00")
    def test_all_time_rereads_the_credits_each_day(self):
        self.listen(1, UNCREDITED, "2024-02-06 12:00:00")
        self.listen(1, DUET, "2024-02-06 12:00:00")
        self.refresh(["all_time"])
        self.assertEqual(len(self.evolution(1, "all_time")), 2)
        # The recordings' days are not recounted after MusicBrainz credits one and renames the other's artist.
        self.client.command("TRUNCATE TABLE recording_artist_cache")
        self.client.insert("recording_artist_cache", [
            (UNCREDITED, [UUID(GUEST)], [{"artist_credit_name": "Guest", "artist_mbid": GUEST, "join_phrase": ""}]),
            (DUET, [UUID(SINGER)], [{"artist_credit_name": "Singer", "artist_mbid": SINGER, "join_phrase": ""}]),
        ], column_names=["recording_mbid", "artist_mbids", "artists"])
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])
        with freeze_time("2024-02-11 12:00"):
            messages = self.refresh(["all_time"], incremental=True)
        self.assertEqual(messages[0]["type"], "clk_artist_evolution_activity_start")
        self.assertEqual(self.evolution(1, "all_time"), [
            {"time_unit": 2024, "artist_mbid": GUEST, "artist_name": "Guest", "listen_count": 1},
            {"time_unit": 2024, "artist_mbid": SINGER, "artist_name": "Singer", "listen_count": 1},
        ])

    @freeze_time("2024-02-10 12:00")
    def test_incremental_refresh_clears_activity_without_credits(self):
        self.listen(1, SOLO, "2024-02-06 12:00:00")
        self.listen(1, UNCREDITED, "2024-02-06 12:00:00")
        self.refresh(["all_time"])
        self.assertEqual(len(self.evolution(1, "all_time")), 1)
        self.delete_listens(f"user_id = 1 AND recording_mbid = '{SOLO}'")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual(batch["data"], [{"user_id": 1, "removed": True}])
        self.assertIsNone(self.evolution(1, "all_time"))
