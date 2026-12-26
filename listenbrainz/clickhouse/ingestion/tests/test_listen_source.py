import json
import unittest
from uuid import uuid4

from sqlalchemy import text

from listenbrainz.clickhouse.ingestion import storage
from listenbrainz.clickhouse.ingestion.enrichment import enrich_listens
from listenbrainz.clickhouse.ingestion.listen_source import (
    LISTEN_SOURCE_MAX_LENGTH, listen_source, listen_source_sql,
)
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.clickhouse.ingestion.tests.test_enrichment import listen
from listenbrainz.clickhouse.ingestion.tests.test_listens import live_listen
from listenbrainz.db.testing import ListensDatabaseTestCase

CASES = [
    ({"music_service": "spotify.com", "media_player": "foobar2000", "submission_client": "x"}, "spotify.com"),
    ({"music_service_name": "Navidrome", "media_player": "foobar2000"}, "Navidrome"),
    ({"listening_from": "Pano", "media_player": "foobar2000"}, "Pano"),
    ({"media_player": "foobar2000", "submission_client": "listenbrainz web"}, "foobar2000"),
    ({"submission_client": "listenbrainz web"}, "listenbrainz web"),
    # A blank or untrimmed value does not hide the next field.
    ({"music_service": "   ", "media_player": " \tVLC\n "}, "VLC"),
    ({"music_service": "", "music_service_name": None, "submission_client": "Pano Scrobbler"}, "Pano Scrobbler"),
    ({"media_player": "x" * (LISTEN_SOURCE_MAX_LENGTH + 20)}, "x" * LISTEN_SOURCE_MAX_LENGTH),
    ({"artist_mbids": ["a"]}, ""),
    ({}, ""),
]


class ListenSourceTest(unittest.TestCase):
    def test_precedence_trimming_and_length(self):
        for additional_info, expected in CASES:
            with self.subTest(additional_info=additional_info):
                self.assertEqual(listen_source(additional_info), expected)

    def test_malformed_additional_info(self):
        for additional_info in (None, "spotify", ["spotify"], 5):
            self.assertEqual(listen_source(additional_info), "")
        # A field that is not text is ignored.
        self.assertEqual(listen_source({"music_service": ["spotify.com"], "media_player": "VLC"}), "VLC")


class ListenSourceSqlTest(ListensDatabaseTestCase):
    def test_backfill_sql_matches_the_live_source(self):
        for additional_info, expected in CASES:
            with self.subTest(additional_info=additional_info):
                value = self.listens_conn.execute(
                    text(f"SELECT {listen_source_sql('CAST(:data AS JSONB)')}"),
                    {"data": json.dumps({"additional_info": additional_info})},
                ).scalar_one()
                self.assertEqual(value, expected)
        # A listen without additional_info
        self.assertEqual(self.listens_conn.execute(
            text(f"SELECT {listen_source_sql('CAST(:data AS JSONB)')}"), {"data": "{}"}).scalar_one(), "")


class ListenSourceEnrichmentTest(ListensDatabaseTestCase):
    def test_enriched_listens_carry_their_source(self):
        rows = enrich_listens(self.listens_conn, [
            listen(1, music_service="open.spotify.com", media_player="VLC"),
            listen(2, media_player="foobar2000", msid=str(uuid4())),
            listen(3, msid=str(uuid4())),
        ])
        self.assertEqual([row["listen_source"] for row in rows], ["open.spotify.com", "foobar2000", ""])


class ListenSourceStorageTest(IngestionTestCase):
    def sources(self):
        return self.client.query("SELECT listen_source FROM effective_listens ORDER BY user_id").result_rows

    def test_source_is_stored_and_old_deliveries_have_none(self):
        with_source = dict(live_listen(), listen_source="Navidrome")
        storage.insert_listens(self.client, [with_source])
        self.assertEqual(self.sources(), [("Navidrome",)])
        # A delivery queued before sources existed still stores, with no source.
        storage.insert_listens(self.client, [dict(live_listen(), user_id=19, event_id=72)])
        self.assertEqual(self.sources(), [("Navidrome",), ("",)])

    def test_invalid_source_writes_nothing(self):
        with self.assertRaises(storage.InvalidEvent):
            storage.insert_listens(self.client, [dict(live_listen(), listen_source=5)])
        self.assertEqual(self.sources(), [])
