"""LB-2130: merged recordings can still have stale ListenBrainz cache rows."""
import logging
from types import SimpleNamespace

from sqlalchemy import text

from listenbrainz.db.testing import ListensDatabaseTestCase
from listenbrainz.listenstore.postgres_listenstore import PostgresListenStore


RELEASE = '5b18963e-c11f-41f9-86bd-b34550bd0027'
ART = 45673385165
PAIRS = [
    ('Cross the Tracks', '44e7f9c7-f132-4cc0-8b1c-ed5ecc7c790f', 'b07a11f7-3217-4f79-a2de-cc1dfb1e9c20'),
    ('Densha ni notte ne!', 'd0a1a349-dc34-4859-88d6-7c20ad9f82e1', '0942cf1d-75b7-422b-9d3d-fe3ed0710147'),
]


class TestRecordingRedirects(ListensDatabaseTestCase):
    def test_manual_mapping_with_stale_cache_row(self):
        conn = self.listens_conn
        store = PostgresListenStore(logging.getLogger(__name__))
        rows = []
        for i, (title, old, current) in enumerate(PAIRS, 1):
            msid = f'10000000-0000-4000-8000-{i:012d}'
            rows.append(SimpleNamespace(user_id=1, recording_msid=msid, submitted_mbid=None))
            conn.execute(text("""
                INSERT INTO mapping.mbid_manual_mapping (recording_msid, recording_mbid, user_id)
                VALUES (:msid, :old, 1)
            """), dict(msid=msid, old=old))
            conn.execute(text("""
                INSERT INTO mapping.recording_mbid_redirect (old_mbid, new_mbid)
                VALUES (:old, :current)
            """), dict(old=old, current=current))
            conn.execute(text("""
                INSERT INTO mapping.mb_metadata_cache
                    (recording_mbid, recording_id, artist_mbids, artist_ids, recording_data,
                     artist_data, tag_data, release_mbid, release_data)
                SELECT mbid, id, ARRAY['20000000-0000-4000-8000-000000000001'::uuid], ARRAY[1],
                       jsonb_build_object('name', CAST(:title AS text)),
                       '{"artists":[{"name":"Artist","join_phrase":""}]}', '{}',
                       CASE WHEN active THEN CAST(:release AS uuid) END,
                       CASE WHEN active THEN jsonb_build_object(
                           'mbid', CAST(:release AS uuid), 'caa_id', CAST(:art AS bigint),
                           'caa_release_mbid', '680aeb46-f591-4c7d-888f-91483f9baa0d')
                       ELSE '{}'::jsonb END
                  FROM (VALUES (CAST(:old AS uuid), :id, false),
                               (CAST(:current AS uuid), :id + 100, true)) AS r(mbid, id, active)
            """), dict(title=title, old=old, current=current, id=i, release=RELEASE, art=ART))

        result = store._fetch_mapping_metadata(rows, conn)
        for row, (title, old, current) in zip(rows, PAIRS):
            with self.subTest(track=title):
                meta = result[1, row.recording_msid, None]
                self.assertTrue(meta.has_metadata)
                self.assertEqual(str(meta.release_mbid), RELEASE)
                self.assertEqual(meta.caa_id, ART)
                self.assertEqual(str(meta.recording_mbid), current)

    def test_redirect_target_not_cached(self):
        conn = self.listens_conn
        store = PostgresListenStore(logging.getLogger(__name__))
        title, old, current = PAIRS[0]
        msid = '10000000-0000-4000-8000-000000000001'
        rows = [SimpleNamespace(user_id=1, recording_msid=msid, submitted_mbid=old)]
        conn.execute(text("""
            INSERT INTO mapping.recording_mbid_redirect (old_mbid, new_mbid)
            VALUES (:old, :current)
        """), dict(old=old, current=current))
        conn.execute(text("""
            INSERT INTO mapping.mb_metadata_cache
                (recording_mbid, recording_id, artist_mbids, artist_ids, recording_data,
                 artist_data, tag_data, release_mbid, release_data)
            VALUES (:old, 1, ARRAY['20000000-0000-4000-8000-000000000001'::uuid],
                    ARRAY[1], jsonb_build_object('name', CAST(:title AS text)),
                    '{"artists":[{"name":"Artist","join_phrase":""}]}', '{}',
                    :release, jsonb_build_object('caa_id', CAST(:art AS bigint)))
        """), dict(old=old, title=title, release=RELEASE, art=ART))
        meta = store._fetch_mapping_metadata(rows, conn)[1, msid, old]
        self.assertTrue(meta.has_metadata)
        self.assertEqual(str(meta.recording_mbid), old)
        self.assertEqual(meta.recording_name, title)
        self.assertEqual(meta.caa_id, ART)
