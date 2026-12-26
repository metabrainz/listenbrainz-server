import json
from unittest.mock import patch
from uuid import UUID

import pyarrow.parquet as pq
from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.metadata_tables import MUSICBRAINZ_TABLES
from listenbrainz.clickhouse.query_worker.release_groups import release_groups
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase, ListensTestCase, TEST_DATA_PATH
from listenbrainz.db import couchdb


EDITION, REISSUE, GROUP, FIRST, SECOND, UNKNOWN, UNTITLED = (str(UUID(int=i)) for i in range(7))
CREDITS = [
    {"artist_credit_name": "First", "artist_mbid": FIRST, "join_phrase": " & "},
    {"artist_credit_name": "Second", "artist_mbid": SECOND, "join_phrase": ""},
]


def create_release_caches(client):
    for table in MUSICBRAINZ_TABLES:
        if table.name in ("release_metadata_cache", "release_group_metadata_cache"):
            client.command(f"CREATE TABLE IF NOT EXISTS {table.name} ({table.columns}) "
                           f"ENGINE = MergeTree ORDER BY {table.order_by}")


class ReleaseGroupSparkTestCase(ListensTestCase):
    def test_spark_fixture_listens_match_spark_results(self):
        create_release_caches(self.client)
        for name in ("release_metadata_cache", "release_group_metadata_cache"):
            rows = pq.read_table(TEST_DATA_PATH / f"{name}.parquet")
            self.client.insert_arrow(name, rows)
        self.load_spark_listens()
        self.store_listens()
        with patch.object(type(self.connection), "from_config", return_value=self.connection):
            batch, = (m for m in release_groups(["all_time"]) if m["type"] == "clk_release_groups")
        expected = json.loads((TEST_DATA_PATH / "user_top_release_groups_output.json").read_text())
        self.assertEqual(batch["data"], expected[0]["data"])


class ReleaseGroupsTestCase(ActivityTestCase):
    query_name = "clickhouse.release_groups"

    def test_groups_editions_with_the_labels_stored_when_counted(self):
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, release_mbid, release_name, artist_name) VALUES
            (1, '2024-01-01', '{EDITION}', 'Submitted', 'Artist'),
            (1, '2024-01-03', '{EDITION}', NULL, ''),
            (1, '2024-01-02', '{REISSUE}', NULL, ''),
            (1, '2024-01-04', '{UNTITLED}', 'Ignored submitted title', 'Artist'),
            (2, '2024-02-01', NULL, NULL, 'No release')
        """)
        create_release_caches(self.client)
        self.client.insert("release_metadata_cache",
                           [(EDITION, GROUP), (REISSUE, GROUP), (UNKNOWN, UNKNOWN), (UNTITLED, UNTITLED)],
                           column_names=["release_mbid", "release_group_mbid"])
        self.client.insert("release_group_metadata_cache",
                           [(GROUP, "Title", "First & Second", [FIRST, SECOND], CREDITS, 8201679314, REISSUE)],
                           column_names=["release_group_mbid", "title", "artist_credit_name", "artist_credit_mbids",
                                         "artists", "caa_id", "caa_release_mbid"])
        self.client.insert("release_group_metadata_cache", [(UNTITLED, "")],
                           column_names=["release_group_mbid", "title"])
        self.store_listens()
        # The stats read the labels stored when the days were counted, not the caches.
        self.client.command("TRUNCATE TABLE release_metadata_cache")
        self.client.command("TRUNCATE TABLE release_group_metadata_cache")
        mapped = {"release_group_name": "Title", "release_group_mbid": GROUP, "artist_name": "First & Second",
                  "artist_mbids": [FIRST, SECOND], "artists": CREDITS, "caa_id": 8201679314,
                  "caa_release_mbid": REISSUE, "listen_count": 3}
        with freeze_time("2024-02-01 12:00"):
            batches = [m for m in self.refresh(["month", "all_time"]) if m["type"] == "clk_release_groups"]
        self.assertEqual([batch["stats_range"] for batch in batches], ["month", "all_time"])
        for batch in batches:
            self.assertEqual(batch["data"][0]["data"], [mapped])
            self.assertEqual(batch["data"][0]["count"], 1)
            self.assertEqual(batch["to_ts"], 1706745600 if batch["stats_range"] == "month" else 1706832000)
            self.assertIsNone(couchdb.fetch_exact_data(self.database_for(batch), "2"))

        # The user resubmits a listen with another release, and the recount finds no cached group for it.
        # ClickHouse 26.3 reads an unqualified column in WHERE as its REPLACE expression.
        self.client.command(f"""
            INSERT INTO listens SELECT * REPLACE (created + INTERVAL 1 DAY AS created,
                toUUID('{UNKNOWN}') AS release_mbid, 'Fallback' AS release_name, 0 AS stored)
            FROM listens WHERE listens.release_mbid = '{REISSUE}'
        """)
        self.delete_listens(f"release_mbid = '{REISSUE}'")
        self.delete_listens(f"release_mbid = '{EDITION}'")
        database = self.database_for(self.refresh(["all_time"])[-1])
        doc = couchdb.fetch_exact_data(database, "1")
        self.assertEqual(doc["count"], 1)
        self.assertEqual(doc["data"], [{"release_group_name": "Fallback", "release_group_mbid": None,
                                        "artist_name": "", "artist_mbids": [], "artists": None, "caa_id": None,
                                        "caa_release_mbid": None, "listen_count": 1}])

    @freeze_time("2024-02-10")
    def test_unmapped_identity_and_empty_titles(self):
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, release_name, artist_name, artist_credit_mbids) VALUES
            (1, '2024-01-15', 'Album', 'Band', ['{FIRST}', '{SECOND}']),
            (1, '2024-01-31', 'ALBUM', 'BAND', ['{FIRST}', '{SECOND}']),
            (1, '2024-01-31', 'Album', 'Band', ['{SECOND}', '{FIRST}']),
            (1, '2024-01-31', 'Album', 'Other band', []),
            (1, '2024-02-01', 'February', 'Band', []),
            (1, '2024-02-01', NULL, 'Band', []), (1, '2024-02-02', '', 'Band', []),
            (2, '2024-03-01', NULL, 'Missing', [])
        """)
        self.delete_listens("user_id = 2")
        january, february = [m for m in self.refresh(["month", "this_month"]) if m["type"] == "clk_release_groups"]
        self.assertEqual(january["to_ts"], february["from_ts"])
        doc = couchdb.fetch_exact_data(self.database_for(january), "1")
        self.assertEqual(doc["count"], 3)
        self.assertEqual([(row["release_group_name"], row["artist_name"], row["artist_mbids"], row["listen_count"])
                          for row in doc["data"]], [
            ("ALBUM", "BAND", [FIRST, SECOND], 2), ("Album", "Other band", [], 1),
            ("Album", "Band", [SECOND, FIRST], 1),
        ])
        self.assertEqual(february["data"][0]["count"], 1)
        self.assertEqual(february["data"][0]["data"][0]["release_group_name"], "February")

    def test_ranking_caps_rows_and_counts_all_named_groups(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, release_name)
            SELECT 1, toDateTime('2024-01-01'), toString(number) FROM numbers(1003)
        """)
        database = self.database_for(self.refresh(["all_time"])[-1])
        doc = couchdb.fetch_exact_data(database, "1")
        self.assertEqual(doc["count"], 1003)
        self.assertEqual([row["release_group_name"] for row in doc["data"]],
                         sorted(map(str, range(1003)), reverse=True)[:1000])
