from uuid import uuid4

import typesense
from sqlalchemy import text

from listenbrainz.clickhouse.ingestion.enrichment import InvalidListenBatch, enrich_listens
from listenbrainz.db.testing import ListensDatabaseTestCase
from listenbrainz.mbid_mapping_writer.mbid_mapper import COLLECTION_NAME_WITHOUT_RELEASE, MBIDMapper


MSID = "dd5368a6-928f-4d67-9ad7-cfce73bb2761"
MBID = "e183db65-6b03-4ea1-a8c1-840e851c9666"
SECOND_MBID = "0a4206f6-b247-43fb-ad46-669c3ce173fe"


def listen(user=1, name="Track", msid=MSID, **extra):
    return {
        "user_id": user,
        "recording_msid": msid,
        "listened_at_us": 100_000_001,
        "created_us": 101_123_456,
        "event_id": 19,
        "track_metadata": {
            "artist_name": "Artist", "track_name": name, "additional_info": extra,
        },
    }


class TestClickHouseEnrichment(ListensDatabaseTestCase):

    def test_per_user_mapping_and_backfill_fallback(self):
        self.listens_conn.execute(text("""
            INSERT INTO mapping.mbid_manual_mapping (user_id, recording_msid, recording_mbid)
                 VALUES (1, :msid, :mbid)
        """), {"msid": MSID, "mbid": MBID})
        self.listens_conn.execute(text("""
            INSERT INTO mapping.mb_metadata_cache
                        (recording_mbid, recording_id, artist_mbids, artist_ids,
                         recording_data, artist_data, tag_data, release_data)
                 VALUES (:mbid, 1, CAST(:artist_mbids AS uuid[]), ARRAY[1, 2], '{"name": "Canonical track"}',
                         '{"artist_credit_id": 4, "name": "Canonical artist"}', '{}', '{}')
        """), {"mbid": MBID, "artist_mbids": [SECOND_MBID, MBID]})
        data = [listen(1, release_mbid=MBID), listen(2, artist_mbids=[MBID, "bad"]), listen(1)]
        del data[1]["event_id"]  # Historical database rows have no outbox ID.
        rows = enrich_listens(self.listens_conn, data)
        self.assertEqual([1, 2, 1], [r["user_id"] for r in rows])
        self.assertEqual(rows[0]["recording_mbid"], MBID)
        self.assertEqual(rows[0]["recording_name"], "Canonical track")
        self.assertEqual(rows[0]["artist_credit_mbids"], [SECOND_MBID, MBID])
        self.assertIsNone(rows[0]["release_mbid"])
        self.assertEqual(rows[0]["created_us"], 101_123_456)
        self.assertEqual(rows[0]["event_id"], 19)
        self.assertEqual(rows[0], rows[2])
        self.assertEqual(rows[1]["recording_name"], "Track")
        self.assertNotIn("event_id", rows[1])
        self.assertEqual(rows[1]["artist_credit_mbids"], [MBID])
        self.assertIsNone(rows[1]["recording_mbid"])


class TestLiveEnrichment(ListensDatabaseTestCase):

    def test_live_search_deduplicates_names_and_keeps_every_listen(self):
        self.listens_conn.execute(text("""
            INSERT INTO mapping.canonical_musicbrainz_data
                        (artist_credit_id, artist_mbids, artist_credit_name, release_mbid, release_name,
                         recording_mbid, recording_name, combined_lookup, score)
                 VALUES (3, CAST(:artist_mbids AS uuid[]), 'Artist', :release_mbid, 'Album',
                         :mbid, 'Track!', 'artisttrack', 1)
        """), {"artist_mbids": [MBID], "release_mbid": SECOND_MBID, "mbid": MBID})
        deferred_msid = str(uuid4())
        self.listens_conn.execute(text("""
            INSERT INTO mapping.mbid_mapping (recording_msid, match_type, check_again)
                 VALUES (:msid, 'no_match', now() + interval '1 day')
        """), {"msid": deferred_msid})

        mapper = MBIDMapper(remove_stop_words=True, retry_on_timeout=False, debug=True)
        mapper.client = typesense.Client({
            "nodes": [{"protocol": "http", "host": "typesense", "port": 8108}],
            "api_key": "listenbrainz-test",
        })
        try:
            mapper.client.collections.create({
                "name": COLLECTION_NAME_WITHOUT_RELEASE, "fields": [{"name": "combined", "type": "string"}],
            })
        except typesense.exceptions.ObjectAlreadyExists:
            pass
        documents = mapper.client.collections[COLLECTION_NAME_WITHOUT_RELEASE].documents
        document = documents.create({
            "combined": "midnight artist", "artist_credit_name": "Artist", "artist_credit_id": 3,
            "artist_mbids": "{" + MBID + "}", "recording_name": "Midnight", "recording_mbid": SECOND_MBID,
            "release_name": "Album", "release_mbid": MBID,
        })
        self.addCleanup(documents[document["id"]].delete)

        fuzzy_msid = str(uuid4())
        data = [
            listen(),
            listen(name="Midnigt", msid=fuzzy_msid),
            listen(name="Unknown", msid=str(uuid4())),
            listen(name="Midnigt", msid=fuzzy_msid),
            listen(2, msid=deferred_msid),
        ]
        for event_id, item in enumerate(data, 1):
            item["event_id"] = event_id
        rows = enrich_listens(self.listens_conn, data, search_missing=True, fuzzy_mapper=mapper)

        self.assertEqual([row["event_id"] for row in rows], [1, 2, 3, 4, 5])
        self.assertEqual([row["recording_name"] for row in rows],
                         ["Track!", "Midnight", "Unknown", "Midnight", "Track"])
        self.assertEqual([row["recording_mbid"] for row in rows], [MBID, SECOND_MBID, None, SECOND_MBID, None])
        # Only the two distinct names missing from the exact lookup need a fuzzy search.
        self.assertEqual(mapper.read_log().count("looking up without release name"), 2)

    def test_required_identity_fields_are_validated_before_lookup(self):
        # A query before the whole batch is validated would raise ResourceClosedError.
        self.listens_conn.close()
        missing_id = listen()
        del missing_id["event_id"]
        for invalid in [
            dict(listen(), schema_version=2), dict(listen(), recording_msid="bad"),
            dict(listen(), created_us=None), dict(listen(), user_id=2**31), missing_id, dict(listen(), event_id=-1),
            dict(listen(), kind="delete"),
            {"timestamp": 100}, {}, None,
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(InvalidListenBatch):
                enrich_listens(self.listens_conn, [listen(), invalid], require_event_id=True)
