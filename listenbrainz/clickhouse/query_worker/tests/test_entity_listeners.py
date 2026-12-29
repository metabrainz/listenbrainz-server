import json
from unittest.mock import patch
from uuid import UUID

import pyarrow.parquet as pq
from freezegun import freeze_time

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse.query_worker.artist_map import ensure_country_cache
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase, TEST_DATA_PATH
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db import couchdb


ARTIST, GUEST, EDITION, REISSUE, GROUP, UNKNOWN = (str(UUID(int=i + 1)) for i in range(6))


@freeze_time("2024-02-01 12:00")
class EntityListenersTestCase(ActivityTestCase):
    mb_artists = [(1, ARTIST, "Artist"), (2, GUEST, "Guest")]

    def setUp(self):
        super().setUp()
        ensure_country_cache(self.client)

    def refresh(self, ranges, entities=None):
        self.store_listens()
        messages = list(functions["clickhouse.entity_listeners"](ranges, entities))
        for message in messages:
            get_handler(message["type"])(message)
        return messages

    def test_spark_listener_fixtures(self):
        self.client.insert_arrow("artist_country_cache", pq.read_table(TEST_DATA_PATH / "artist_country_code.parquet"))
        for name in ("release_metadata_cache", "release_group_metadata_cache"):
            self.client.insert_arrow(name, pq.read_table(TEST_DATA_PATH / f"{name}.parquet"))
        self.load_spark_listens()
        # Exercise multiple RabbitMQ batches for each of the two databases.
        with patch("listenbrainz.clickhouse.query_worker.entity_listeners.BATCH_SIZE", 10):
            messages = self.refresh(["all_time"])
        for entity, singular in [("artists", "artist"), ("release_groups", "release_group")]:
            expected, = json.loads((TEST_DATA_PATH / f"user_top_{singular}_listeners_output.json").read_text())
            batches = [m["data"] for m in messages if m["type"] == f"clk_{entity}_listeners"]
            self.assertGreater(len(batches), 1)
            self.assertCountEqual([doc for batch in batches for doc in batch], expected["data"])
            for record in expected["data"]:
                mbid = record[f"{singular}_mbid"]
                doc = couchdb.fetch_clickhouse_stats(f"clickhouse_{entity}_listeners_all_time_", mbid)
                self.assertEqual(doc["_id"], mbid)
                self.assertEqual({key: doc[key] for key in record}, record)

    def test_uncapped_totals_and_listener_limit(self):
        self.client.insert("artist_country_cache", [(ARTIST, "Artist", None), (GUEST, "Guest", "GBR")])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            SELECT if(number < 510, 1, number - 508), toDateTime('2024-01-01') + number,
                   'Credit', ['{ARTIST}', '{GUEST}'] FROM numbers(521)
        """)
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            VALUES (1, '2024-01-02', 'Artist', ['{ARTIST}']), (2, '2024-01-03', 'Artist', []),
                   (2, '2024-01-04', 'Unknown', ['{UNKNOWN}'])
        """)
        _, batch, _ = self.refresh(["month"], ["artists"])
        docs = {doc["artist_mbid"]: doc for doc in batch["data"]}
        self.assertEqual(docs.keys(), {ARTIST, GUEST})
        for mbid, first in [(ARTIST, 511), (GUEST, 510)]:
            self.assertEqual(docs[mbid]["total_listen_count"], first + 11)
            self.assertEqual(docs[mbid]["total_user_count"], 12)
            self.assertEqual(docs[mbid]["listeners"], [
                {"user_id": 1, "listen_count": first},
                *({"user_id": user, "listen_count": 1} for user in range(12, 3, -1)),
            ])

    def test_artist_identity_across_cache_refreshes(self):
        self.client.command("TRUNCATE TABLE artist_metadata_cache")
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (1, '2024-01-01', 'Submitted Artist', ['{ARTIST}']), (1, '2024-01-02', 'Alias', ['{ARTIST}'])
        """)
        self.store_listens()
        self.set_artist_cache(self.mb_artists)
        self.client.insert("artist_country_cache", [(ARTIST, "Artist", "CAN")])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (1, '2024-01-03', 'Artist', ['{ARTIST}']), (2, '2024-01-04', 'Artist', ['{ARTIST}'])
        """)
        _, batch, _ = self.refresh(["month"], ["artists"])
        self.assertEqual(self.client.command("SELECT uniqExact(artist_id) FROM user_artist_stats_daily_live"), 3)
        self.assertEqual(batch["data"], [{
            "artist_mbid": ARTIST, "artist_name": "Artist", "total_listen_count": 4, "total_user_count": 2,
            "listeners": [{"user_id": 1, "listen_count": 3}, {"user_id": 2, "listen_count": 1}],
        }])

    def test_refresh_removes_deleted_entity_and_preserves_spark_data(self):
        spark = "artists_listeners_month_20240201"
        couchdb.create_database(spark)
        couchdb.insert_data(spark, [{"_id": ARTIST, "total_listen_count": 123}])
        self.client.insert("artist_country_cache", [(ARTIST, "Artist", "CAN")])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_credit_mbids)
            VALUES (1, '2024-01-01', ['{ARTIST}'])
        """)
        _, batch, _ = self.refresh(["month", "month"], ["artists", "artists"])
        prefix = "clickhouse_artists_listeners_month_"
        self.assertEqual(couchdb.fetch_clickhouse_stats(prefix, ARTIST)["total_listen_count"], 1)

        self.delete_listens("user_id = 1")
        _, before_maintenance, _ = functions["clickhouse.entity_listeners"](["month"], ["artists"])
        self.assertEqual(before_maintenance["data"], batch["data"])

        functions["clickhouse.maintain_live_stats"]()
        start, end = functions["clickhouse.entity_listeners"](["month"], ["artists"])
        for message in (start, end, batch):
            get_handler(message["type"])(message)
        self.assertEqual(couchdb.list_databases(prefix), [prefix + start["run_id"]])
        self.assertIsNone(couchdb.fetch_clickhouse_stats(prefix, ARTIST))
        self.assertEqual(couchdb.fetch_exact_data(spark, ARTIST)["total_listen_count"], 123)

    def test_default_ranges_and_empty_reports(self):
        messages = self.refresh(None)
        self.assertCountEqual([(m["stats_range"], m["type"]) for m in messages], [
            (stats_range, f"clk_{entity}_listeners_{action}")
            for stats_range in ALLOWED_STATISTICS_RANGE for entity in ("artists", "release_groups")
            for action in ("start", "end")
        ])

    def test_invalid_requests(self):
        for ranges, entities in [([], None), (["invalid"], None), (None, []), (None, ["recordings"])]:
            with self.assertRaises(ValueError):
                next(functions["clickhouse.entity_listeners"](ranges, entities))

    def test_month_uses_job_start_when_cache_setup_crosses_midnight(self):
        self.client.insert("artist_country_cache", [(ARTIST, "Artist", "CAN")])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_credit_mbids)
            VALUES (1, '2024-01-31', ['{ARTIST}']), (2, '2024-02-01', ['{ARTIST}'])
        """)
        with freeze_time("2024-01-31 23:59") as clock:
            with patch("listenbrainz.clickhouse.query_worker.entity_listeners.ensure_country_cache",
                       side_effect=lambda client: clock.move_to("2024-02-01")):
                _, batch, _ = self.refresh(["this_month"], ["artists"])
        self.assertEqual(batch["data"][0]["listeners"], [{"user_id": 1, "listen_count": 1}])

    def test_group_editions_and_range_boundaries(self):
        self.client.insert("release_metadata_cache", [(EDITION, GROUP), (REISSUE, GROUP)],
                           column_names=["release_mbid", "release_group_mbid"])
        self.client.insert("release_group_metadata_cache", [(GROUP, "Album", "A & B", [ARTIST, GUEST], 45, REISSUE)],
                           column_names=["release_group_mbid", "title", "artist_credit_name", "artist_credit_mbids",
                                         "caa_id", "caa_release_mbid"])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, release_name, release_mbid) VALUES
            (1, '2024-01-01', 'Edition', '{EDITION}'), (1, '2024-01-31 23:59:59', 'Reissue', '{REISSUE}'),
            (2, '2024-02-01', 'Edition', '{EDITION}'), (3, '2024-02-02', 'Future', '{REISSUE}'),
            (4, '2024-01-02', 'Unmatched', '{UNKNOWN}'), (5, '2024-01-03', 'Album', NULL)
        """)
        messages = self.refresh(["month", "this_month", "all_time"], ["release_groups"])
        january, february, all_time = (m for m in messages if m["type"] == "clk_release_groups_listeners")
        self.assertEqual(january["to_ts"], february["from_ts"])
        self.assertEqual(january["data"], [{
            "release_group_mbid": GROUP, "release_group_name": "Album", "artist_name": "A & B",
            "artist_mbids": [ARTIST, GUEST], "caa_id": 45, "caa_release_mbid": REISSUE,
            "listeners": [{"user_id": 1, "listen_count": 2}], "total_user_count": 1, "total_listen_count": 2,
        }])
        self.assertEqual(february["data"][0]["listeners"], [{"user_id": 2, "listen_count": 1}])
        self.assertEqual(all_time["data"][0]["total_listen_count"], 3)
        self.assertEqual(all_time["data"][0]["total_user_count"], 2)
