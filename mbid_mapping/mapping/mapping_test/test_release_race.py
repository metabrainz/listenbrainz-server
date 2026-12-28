"""Exercise the daily mapping swap between two incremental runs on disposable databases."""
from datetime import datetime
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import os

import psycopg2
import psycopg2.extras

import config
from mapping import mb_cache_base as base
from mapping.canonical_recording_release_redirect import CanonicalRecordingReleaseRedirect
from mapping.mb_metadata_cache import incremental_update_mb_metadata_cache, MB_METADATA_CACHE_TIMESTAMP_KEY

RELEASE = '5b18963e-c11f-41f9-86bd-b34550bd0027'
TRACKS = {
    8: ('dfdf55f5-0443-4dfd-91bf-56e2c9e27be7', 'I Like the Way'),
    9: ('11fc93f3-507d-44f9-b82b-b76eff6d1990', 'Trick Terminal'),
    38: ('1cc2df24-1adb-4f49-8bbc-c578d004da9d', 'TRAIN-A-GO-GO!'),
    42: ('ae34cfd0-4660-43fd-a603-e1930c489729', 'Infinite Sky'),
    49: ('a8ccf3e0-a8c0-44c8-bbb4-9661a954522c', "It's All About the Funk"),
    57: ('738cfee2-75ae-48c2-b10a-6a357fd0deeb', 'Seventh Stage -Multi Track Beat-'),
    65: ('8589afda-f9e3-414d-b3a1-b0f643687bb4', "I'm the Music"),
}
CONTROL = 'cc73b13e-5eef-4756-896b-4ef2df9dd14a'


class TestReleaseRace(TestCase):
    def setUp(self):
        if not os.getenv('LB2130_PORT'):
            self.skipTest('Requires the isolated LB2130 PostgreSQL test cluster')
        port = int(os.environ['LB2130_PORT'])
        self.mb = psycopg2.connect(host='127.0.0.1', port=port, dbname='lb2130_source_test')
        self.lb = psycopg2.connect(host='127.0.0.1', port=port, dbname='listenbrainz_listens_test')
        self.addCleanup(self.mb.close)
        self.addCleanup(self.lb.close)
        settings = patch.multiple(config, MB_DATABASE_MASTER_URI=self.mb.dsn,
                                  SQLALCHEMY_LISTENS_URI=self.lb.dsn, create=True)
        settings.start()
        self.addCleanup(settings.stop)
        with self.mb, self.mb.cursor() as c:
            c.execute(Path(__file__).with_name('release_race.sql').read_text())
            for pos, (gid, name) in {**TRACKS, 74: (CONTROL, 'On My Track')}.items():
                c.execute("""INSERT INTO musicbrainz.recording VALUES
                             (%s,%s,%s,1,180000,'2025-12-01')""", (pos, gid, name))
                c.execute('INSERT INTO musicbrainz.track VALUES (%s,1)', (pos,))
            c.execute("""INSERT INTO mapping.canonical_recording_release_redirect
                         (recording_mbid,release_mbid) VALUES (%s,%s)""", (CONTROL, RELEASE))
        with self.lb, self.lb.cursor() as c:
            c.execute("""CREATE TABLE mapping.canonical_recording_redirect_tmp
                         (recording_mbid uuid, canonical_release_mbid uuid);
                         CREATE TABLE mapping.canonical_musicbrainz_data_tmp
                         (recording_mbid uuid, release_mbid uuid)""")
            for gid, name in [(CONTROL, 'On My Track'), *TRACKS.values()]:
                c.execute('INSERT INTO mapping.canonical_musicbrainz_data_tmp VALUES (%s,%s)', (gid, RELEASE))
            c.execute("""INSERT INTO mapping.mb_metadata_cache
                         (recording_mbid, recording_id, artist_mbids, artist_ids, recording_data,
                          artist_data, tag_data, release_data)
                         VALUES (%s,74,ARRAY[gen_random_uuid()],ARRAY[1],'{}','{}','{}','{}')""", (CONTROL,))
        base.update_metadata_cache_timestamp(self.lb, datetime(2026, 1, 1), MB_METADATA_CACHE_TIMESTAMP_KEY)

    def tick(self, hour):
        with patch.object(base, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 1, hour)
            incremental_update_mb_metadata_cache(True)
        print('Watermark:', base.select_metadata_cache_timestamp(self.lb, MB_METADATA_CACHE_TIMESTAMP_KEY))

    def publish(self):
        mapping = CanonicalRecordingReleaseRedirect(self.lb, self.mb)
        mapping.run(no_swap=True)
        mapping.swap_into_production(no_swap_transaction=True, swap_conn=self.mb)
        self.mb.commit()

    def snapshot(self):
        with self.lb.cursor() as c:
            c.execute("""SELECT recording_mbid::text, release_mbid::text, release_data->>'caa_id'
                           FROM mapping.mb_metadata_cache""")
            return {gid: (rel, art) for gid, rel, art in c}

    def test_late_release(self):
        self.tick(4)
        before = self.snapshot()
        self.assertEqual(before[CONTROL][0], RELEASE)
        self.assertTrue(all(before[gid] == (None, None) for gid, _ in TRACKS.values()))
        self.assertEqual(base.select_metadata_cache_timestamp(self.lb, MB_METADATA_CACHE_TIMESTAMP_KEY),
                         datetime(2026, 1, 1, 4))
        print('04:00 control has release; seven cached recordings lack release metadata')
        self.publish()
        with self.mb.cursor() as c:
            c.execute('SELECT count(*) FROM mapping.canonical_recording_release_redirect WHERE release_mbid=%s', (RELEASE,))
            self.assertEqual(c.fetchone()[0], 8)
        print('05:00 canonical publication: 8 associations, no timestamp changes to soundtrack')
        with self.mb, self.mb.cursor() as c:
            # Unrelated changes keep the second run nonempty even on the old implementation.
            c.execute("""INSERT INTO musicbrainz.recording VALUES
                         (90,gen_random_uuid(),'Unrelated',1,200000,'2026-01-01 06:00+00')""")
        self.tick(8)
        after = self.snapshot()
        for gid, name in TRACKS.values():
            with self.subTest(track=name):
                print(name, gid, 'release and artwork:', after[gid])
                self.assertEqual(after[gid], (RELEASE, '45660074470'))

        # Replay one change with no new MusicBrainz edits. A failed cache
        # write must leave the event available for the next incremental run.
        gid, _ = TRACKS[8]
        with self.mb, self.mb.cursor() as c:
            c.execute("SELECT count(*) FROM mapping.pending_release_changes")
            self.assertEqual(c.fetchone()[0], 0)
            c.execute("""INSERT INTO mapping.pending_release_changes (recording_mbid)
                         VALUES (%s) RETURNING change_id""", (gid,))
            change_id = c.fetchone()[0]
        with self.lb, self.lb.cursor() as c:
            c.execute("DELETE FROM mapping.mb_metadata_cache WHERE recording_mbid = %s", (gid,))

        with patch.object(base, 'insert_rows', side_effect=RuntimeError('cache write failed')):
            with self.assertRaisesRegex(RuntimeError, 'cache write failed'):
                self.tick(12)
        self.assertNotIn(gid, self.snapshot())
        self.assertEqual(base.select_metadata_cache_timestamp(self.lb, MB_METADATA_CACHE_TIMESTAMP_KEY),
                         datetime(2026, 1, 1, 8))
        with self.mb.cursor() as c:
            c.execute("SELECT change_id, recording_mbid::text FROM mapping.pending_release_changes")
            self.assertEqual(c.fetchall(), [(change_id, gid)])

        self.tick(16)
        self.assertEqual(self.snapshot()[gid], (RELEASE, '45660074470'))
        with self.mb.cursor() as c:
            c.execute("SELECT count(*) FROM mapping.pending_release_changes")
            self.assertEqual(c.fetchone()[0], 0)
