from uuid import UUID

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.metadata_tables import ARTIST_COUNTRY_CACHE
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.db import couchdb


BRITISH, SCOTTISH, AMERICAN, STATELESS, UNCACHED, UNNAMED = (str(UUID(int=i + 1)) for i in range(6))


@freeze_time("2024-02-01 12:00")
class ArtistMapTestCase(ActivityTestCase):
    query_name = "clickhouse.artist_map"

    mb_artists = [(1, BRITISH, "British"), (2, SCOTTISH, "Scottish"), (3, AMERICAN, "American"),
                  (4, STATELESS, "Stateless"), (5, UNNAMED, "")]

    def set_countries(self, countries):
        table = ARTIST_COUNTRY_CACHE
        self.client.command(f"CREATE TABLE {table.name} ({table.columns}) ENGINE = MergeTree ORDER BY {table.order_by}")
        self.client.insert(table.name, [(UUID(mbid), "", country) for mbid, country in countries])

    def listen(self, user_id, artist_name, mbids, count):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            SELECT {user_id:UInt32}, toDateTime('2024-01-15') + number, {name:String}, {mbids:Array(UUID)}
              FROM numbers({count:UInt32})
        """, parameters={"user_id": user_id, "name": artist_name, "mbids": mbids, "count": count})

    def artist_map(self, user_id, range_="all_time"):
        doc = couchdb.fetch_clickhouse_stats(f"clickhouse_artist_map_{range_}_", user_id)
        return None if doc is None else doc["data"]

    def test_groups_the_top_artists_by_country(self):
        self.set_countries([(BRITISH, "GBR"), (SCOTTISH, "GBR"), (AMERICAN, "USA"), (STATELESS, None),
                            (UNNAMED, "FRA")])
        self.listen(1, "credit", [BRITISH], 3)
        self.listen(1, "credit", [SCOTTISH, AMERICAN], 4)
        self.listen(1, "Unmapped", [], 9)
        self.listen(1, "credit", [STATELESS], 9)
        self.listen(1, "credit", [UNNAMED], 9)
        self.listen(2, "Unmapped", [], 1)
        self.listen(2, "credit", [STATELESS], 1)
        messages = self.refresh(["month", "all_time"])
        self.assertEqual([m["type"] for m in messages], ["clk_artist_map_start", "clk_artist_map",
                                                         "clk_artist_map_end"] * 2)
        for range_ in ("month", "all_time"):
            self.assertEqual(self.artist_map(1, range_), [
                {"country": "GBR", "artist_count": 2, "listen_count": 7, "artists": [
                    {"artist_name": "Scottish", "artist_mbid": SCOTTISH, "listen_count": 4},
                    {"artist_name": "British", "artist_mbid": BRITISH, "listen_count": 3},
                ]},
                {"country": "USA", "artist_count": 1, "listen_count": 4, "artists": [
                    {"artist_name": "American", "artist_mbid": AMERICAN, "listen_count": 4},
                ]},
            ])
            # As in Spark, a user without an artist from a known country has no map.
            self.assertIsNone(self.artist_map(2, range_))

    def test_country_of_an_unmatched_artist_mbid(self):
        self.set_countries([(UNCACHED, "DEU")])
        self.listen(1, "Submitted", [UNCACHED], 1)
        self.refresh(["all_time"])
        self.assertEqual(self.artist_map(1), [{"country": "DEU", "artist_count": 1, "listen_count": 1, "artists": [
            {"artist_name": "Submitted", "artist_mbid": UNCACHED, "listen_count": 1},
        ]}])

    def test_only_the_top_artists_are_mapped(self):
        self.set_countries([(BRITISH, "GBR"), (AMERICAN, "USA")])
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name)
            SELECT 1, toDateTime('2024-01-01') + number, toString(intDiv(number, 2)) FROM numbers(2000)
        """)
        self.listen(1, "credit", [BRITISH], 2)
        self.listen(1, "credit", [AMERICAN], 1)
        self.refresh(["all_time"])
        # The British artist ties with 1000 unmapped artists at the cutoff and, as in the top artists, ranks
        # above them by name. The American artist ranks below the cutoff.
        self.assertEqual(self.artist_map(1), [{"country": "GBR", "artist_count": 1, "listen_count": 2, "artists": [
            {"artist_name": "British", "artist_mbid": BRITISH, "listen_count": 2},
        ]}])

    def test_incremental_refresh_clears_a_map_without_countries(self):
        self.set_countries([(BRITISH, "GBR")])
        self.listen(1, "credit", [BRITISH], 1)
        self.listen(1, "Unmapped", [], 1)
        self.refresh(["all_time"])
        self.assertEqual(self.artist_map(1)[0]["country"], "GBR")
        self.delete_listens("user_id = 1 AND artist_name = 'credit'")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual(batch["data"], [{"user_id": 1, "removed": True}])
        self.assertIsNone(self.artist_map(1))

    def test_all_time_rereads_the_countries_each_day(self):
        self.set_countries([(BRITISH, None)])
        self.listen(1, "credit", [BRITISH], 1)
        self.refresh(["all_time"])
        self.assertIsNone(self.artist_map(1))
        self.client.command(f"TRUNCATE TABLE {ARTIST_COUNTRY_CACHE.name}")
        self.client.insert(ARTIST_COUNTRY_CACHE.name, [(UUID(BRITISH), "", "GBR")])
        # The same day, an incremental refresh only recomputes users with changes.
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])
        with freeze_time("2024-02-02 12:00"):
            messages = self.refresh(["all_time"], incremental=True)
        self.assertEqual(messages[0]["type"], "clk_artist_map_start")
        self.assertEqual(self.artist_map(1), [{"country": "GBR", "artist_count": 1, "listen_count": 1, "artists": [
            {"artist_name": "British", "artist_mbid": BRITISH, "listen_count": 1},
        ]}])

    def test_artist_without_metadata_is_left_out(self):
        self.set_countries([(BRITISH, "GBR"), (AMERICAN, "USA")])
        self.listen(1, "credit", [BRITISH], 2)
        self.listen(1, "credit", [AMERICAN], 1)
        self.store_listens()
        self.client.command("DELETE FROM artist_metadata_live WHERE artist_id = 1",
                            settings={"lightweight_deletes_sync": 2})
        self.refresh(["all_time"])
        self.assertEqual(self.artist_map(1), [{"country": "USA", "artist_count": 1, "listen_count": 1, "artists": [
            {"artist_name": "American", "artist_mbid": AMERICAN, "listen_count": 1},
        ]}])

    def test_without_the_country_cache(self):
        self.listen(1, "credit", [BRITISH], 1)
        self.refresh(["all_time"])
        self.assertIsNone(self.artist_map(1))
        self.assertEqual(self.client.command(f"SELECT count() FROM {ARTIST_COUNTRY_CACHE.name}"), 0)
