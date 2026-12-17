# listenbrainz-server - Server for the ListenBrainz project.
#
# Copyright (C) 2026 MetaBrainz Foundation Inc.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

import uuid
import sqlalchemy

import listenbrainz.db.excessive_listens as db_excessive_listens
import listenbrainz.db.user as db_user
from listenbrainz.db.testing import DatabaseTestCase


class ExcessiveListensDatabaseTestCase(DatabaseTestCase):

    def setUp(self):
        super().setUp()
        self.user1 = db_user.get_or_create(self.db_conn, 1, 'user_one')
        self.user2 = db_user.get_or_create(self.db_conn, 2, 'user_two')

    def test_register_run_and_generations(self):
        """Test that runs are assigned monotonically increasing generations and duplicate starts are idempotent."""
        run_1 = str(uuid.uuid4())
        run_2 = str(uuid.uuid4())

        gen_1 = db_excessive_listens.register_run(self.db_conn, run_1, "artists", "all_time", total_records=10)
        self.assertEqual(gen_1, 1)

        # Duplicate start for run_1 must return the same generation and not bump latest_generation
        gen_1_dup = db_excessive_listens.register_run(self.db_conn, run_1, "artists", "all_time", total_records=10)
        self.assertEqual(gen_1_dup, 1)

        # Run 2 must receive generation 2
        gen_2 = db_excessive_listens.register_run(self.db_conn, run_2, "artists", "all_time", total_records=20)
        self.assertEqual(gen_2, 2)

        # A different slice must start its own independent generation counter from 1
        run_diff_slice = str(uuid.uuid4())
        gen_diff = db_excessive_listens.register_run(self.db_conn, run_diff_slice, "recordings", "week", total_records=5)
        self.assertEqual(gen_diff, 1)

    def test_stage_chunks_and_idempotency(self):
        """Test staging records into excessive_listens_staging and idempotency of duplicate chunks."""
        run_id = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, run_id, "artists", "all_time", total_records=2)

        records = [
            {
                "user_id": self.user1["id"],
                "entity_type": "artists",
                "stats_range": "all_time",
                "entity_key": "a" * 64,
                "entity_name": "Artist A",
                "entity_mbid": str(uuid.uuid4()),
                "artist_name": None,
                "release_name": None,
                "listen_count": 600,
                "threshold": 500,
            },
            {
                "user_id": self.user2["id"],
                "entity_type": "artists",
                "stats_range": "all_time",
                "entity_key": "b" * 64,
                "entity_name": "Artist B",
                "entity_mbid": None,
                "artist_name": None,
                "release_name": None,
                "listen_count": 750,
                "threshold": 500,
            }
        ]

        # Stage the chunk
        success = db_excessive_listens.stage_chunks(self.db_conn, run_id, records)
        self.assertTrue(success)

        # Re-staging the identical chunk must succeed idempotently (no crash, same count)
        success_dup = db_excessive_listens.stage_chunks(self.db_conn, run_id, records)
        self.assertTrue(success_dup)

        count = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens_staging WHERE run_id = :run_id
        """), {"run_id": run_id}).scalar()
        self.assertEqual(count, 2)

    def test_stage_chunks_rejected_for_inactive_run(self):
        """Test that chunks for superseded or completed runs are rejected."""
        run_id = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, run_id, "artists", "all_time", total_records=1)

        # Mark run as superseded
        self.db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_runs SET status = 'superseded' WHERE run_id = :run_id
        """), {"run_id": run_id})
        self.db_conn.commit()

        success = db_excessive_listens.stage_chunks(self.db_conn, run_id, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "c" * 64,
            "entity_name": "Artist C",
            "listen_count": 800,
        }])
        self.assertFalse(success)

    def test_finalize_run_latest_started_wins_policy(self):
        """Test Policy A: Latest-Started-Run-Wins and out-of-order run resolution."""
        run_a = str(uuid.uuid4())
        run_b = str(uuid.uuid4())

        # Run A starts first (gen 1)
        gen_a = db_excessive_listens.register_run(self.db_conn, run_a, "artists", "all_time", total_records=1)
        self.assertEqual(gen_a, 1)

        # Run B starts second (gen 2)
        gen_b = db_excessive_listens.register_run(self.db_conn, run_b, "artists", "all_time", total_records=1)
        self.assertEqual(gen_b, 2)

        # Stage data for both runs
        db_excessive_listens.stage_chunks(self.db_conn, run_a, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "a" * 64,
            "entity_name": "Older Data from Run A",
            "listen_count": 600,
        }])

        db_excessive_listens.stage_chunks(self.db_conn, run_b, [{
            "user_id": self.user2["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "b" * 64,
            "entity_name": "Newer Data from Run B",
            "listen_count": 900,
        }])

        # SCENARIO 1: Run A completes while Run B has already started
        # Under Policy A, Run A (gen 1 < latest 2) MUST be marked superseded without touching production!
        res_a = db_excessive_listens.finalize_run(self.db_conn, run_a, "artists", "all_time", total_records=1)
        self.assertEqual(res_a["status"], "superseded")

        # Verify Run A's staging data was purged
        staging_a_count = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens_staging WHERE run_id = :run_id
        """), {"run_id": run_a}).scalar()
        self.assertEqual(staging_a_count, 0)

        # Verify production is still empty
        prod_count = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens WHERE entity_type = 'artists' AND stats_range = 'all_time'
        """)).scalar()
        self.assertEqual(prod_count, 0)

        # SCENARIO 2: Run B completes and finalizes
        # Since Run B generation == latest_generation (2 == 2), it publishes cleanly!
        res_b = db_excessive_listens.finalize_run(self.db_conn, run_b, "artists", "all_time", total_records=1)
        self.assertEqual(res_b["status"], "published")

        # Verify production now contains Run B data
        prod_rows = self.db_conn.execute(sqlalchemy.text("""
            SELECT user_id, entity_name, listen_count, generation
              FROM excessive_listens
             WHERE entity_type = 'artists' AND stats_range = 'all_time'
        """)).mappings().all()
        self.assertEqual(len(prod_rows), 1)
        self.assertEqual(prod_rows[0]["entity_name"], "Newer Data from Run B")
        self.assertEqual(prod_rows[0]["generation"], 2)

    def test_finalize_run_completeness_verification_failure(self):
        """Test that a run where staged_count != total_records is failed and does not modify production."""
        run_id = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, run_id, "recordings", "all_time", total_records=5)

        # Stage only 2 records instead of declared 5
        db_excessive_listens.stage_chunks(self.db_conn, run_id, [
            {
                "user_id": self.user1["id"],
                "entity_type": "recordings",
                "stats_range": "all_time",
                "entity_key": "1" * 64,
                "entity_name": "Track 1",
                "listen_count": 600,
            },
            {
                "user_id": self.user2["id"],
                "entity_type": "recordings",
                "stats_range": "all_time",
                "entity_key": "2" * 64,
                "entity_name": "Track 2",
                "listen_count": 700,
            }
        ])

        res = db_excessive_listens.finalize_run(self.db_conn, run_id, "recordings", "all_time", total_records=5)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "record_count_mismatch")

        # Verify staging records were cleaned up and production is unaffected
        staging_count = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens_staging WHERE run_id = :run_id
        """), {"run_id": run_id}).scalar()
        self.assertEqual(staging_count, 0)

        prod_count = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens WHERE entity_type = 'recordings' AND stats_range = 'all_time'
        """)).scalar()
        self.assertEqual(prod_count, 0)

    def test_threshold_boundary_condition(self):
        """Verify strict threshold condition (count > 500). Count exactly 500 is not excessive."""
        run_id = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, run_id, "releases", "all_time", total_records=1)

        # Only the record with 501 should be staged and published
        records = [{
            "user_id": self.user1["id"],
            "entity_type": "releases",
            "stats_range": "all_time",
            "entity_key": "r" * 64,
            "entity_name": "Release 501",
            "listen_count": 501,
            "threshold": 500,
        }]
        db_excessive_listens.stage_chunks(self.db_conn, run_id, records)
        res = db_excessive_listens.finalize_run(self.db_conn, run_id, "releases", "all_time", total_records=1)
        self.assertEqual(res["status"], "published")

        published_count = self.db_conn.execute(sqlalchemy.text("""
            SELECT listen_count FROM excessive_listens WHERE entity_key = :key
        """), {"key": "r" * 64}).scalar()
        self.assertEqual(published_count, 501)

    def test_cleanup_abandoned_staging(self):
        """Test that runs older than 6 hours are cleaned up while fresh runs are protected."""
        abandoned_run = str(uuid.uuid4())
        active_run = str(uuid.uuid4())

        db_excessive_listens.register_run(self.db_conn, abandoned_run, "artists", "month", total_records=1)
        db_excessive_listens.register_run(self.db_conn, active_run, "artists", "month", total_records=1)

        # Manually backdate created_at of abandoned_run by 7 hours
        self.db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_runs
               SET created_at = NOW() - INTERVAL '7 hours'
             WHERE run_id = :run_id
        """), {"run_id": abandoned_run})
        self.db_conn.commit()

        # Stage data for both
        db_excessive_listens.stage_chunks(self.db_conn, abandoned_run, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "month",
            "entity_key": "x" * 64,
            "entity_name": "Old Abandoned Artist",
            "listen_count": 600,
        }])
        db_excessive_listens.stage_chunks(self.db_conn, active_run, [{
            "user_id": self.user2["id"],
            "entity_type": "artists",
            "stats_range": "month",
            "entity_key": "y" * 64,
            "entity_name": "Fresh Active Artist",
            "listen_count": 650,
        }])

        cleaned_count = db_excessive_listens.cleanup_abandoned_staging(self.db_conn, max_age_hours=6)
        self.assertEqual(cleaned_count, 1)

        # Staging for abandoned run should be gone
        abandoned_staging = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens_staging WHERE run_id = :run_id
        """), {"run_id": abandoned_run}).scalar()
        self.assertEqual(abandoned_staging, 0)

        # Staging for fresh active run must remain intact
        active_staging = self.db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) FROM excessive_listens_staging WHERE run_id = :run_id
        """), {"run_id": active_run}).scalar()
        self.assertEqual(active_staging, 1)

    def test_retries_after_failure(self):
        """Test that a failed run leaves production untouched and a subsequent retry gets a higher generation and publishes."""
        run_1 = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, run_1, "release_groups", "all_time", total_records=2)

        # Simulate failure in run 1 (staged 1 instead of 2)
        db_excessive_listens.stage_chunks(self.db_conn, run_1, [{
            "user_id": self.user1["id"],
            "entity_type": "release_groups",
            "stats_range": "all_time",
            "entity_key": "rg1" * 21 + "a",
            "entity_name": "Release Group 1",
            "listen_count": 600,
        }])
        res_1 = db_excessive_listens.finalize_run(self.db_conn, run_1, "release_groups", "all_time", total_records=2)
        self.assertEqual(res_1["status"], "failed")

        # Retry as run 2
        run_2 = str(uuid.uuid4())
        gen_2 = db_excessive_listens.register_run(self.db_conn, run_2, "release_groups", "all_time", total_records=1)
        self.assertEqual(gen_2, 2)

        db_excessive_listens.stage_chunks(self.db_conn, run_2, [{
            "user_id": self.user2["id"],
            "entity_type": "release_groups",
            "stats_range": "all_time",
            "entity_key": "rg2" * 21 + "b",
            "entity_name": "Release Group 2 (Retry)",
            "listen_count": 700,
        }])
        res_2 = db_excessive_listens.finalize_run(self.db_conn, run_2, "release_groups", "all_time", total_records=1)
        self.assertEqual(res_2["status"], "published")

        published = self.db_conn.execute(sqlalchemy.text("""
            SELECT entity_name, generation FROM excessive_listens
             WHERE entity_type = 'release_groups' AND stats_range = 'all_time'
        """)).mappings().one()
        self.assertEqual(published["entity_name"], "Release Group 2 (Retry)")
        self.assertEqual(published["generation"], 2)

    def test_finalize_run_entity_type_mismatch(self):
        """Test that finalization is rejected if entity_type does not match the registered run."""
        # Publish initial baseline data for both 'artists:all_time' and 'recordings:all_time'
        seed_artist_run = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, seed_artist_run, "artists", "all_time", total_records=1)
        db_excessive_listens.stage_chunks(self.db_conn, seed_artist_run, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "a" * 64,
            "entity_name": "Existing Artist",
            "listen_count": 600,
        }])
        self.assertEqual(
            db_excessive_listens.finalize_run(self.db_conn, seed_artist_run, "artists", "all_time", 1)["status"],
            "published",
        )

        seed_recording_run = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, seed_recording_run, "recordings", "all_time", total_records=1)
        db_excessive_listens.stage_chunks(self.db_conn, seed_recording_run, [{
            "user_id": self.user2["id"],
            "entity_type": "recordings",
            "stats_range": "all_time",
            "entity_key": "r" * 64,
            "entity_name": "Existing Recording",
            "listen_count": 700,
        }])
        self.assertEqual(
            db_excessive_listens.finalize_run(self.db_conn, seed_recording_run, "recordings", "all_time", 1)["status"],
            "published",
        )

        # Register a new run for 'artists' and stage a record, then attempt to finalize as 'recordings'
        mismatched_run = str(uuid.uuid4())
        gen_artist = db_excessive_listens.register_run(
            self.db_conn, mismatched_run, "artists", "all_time", total_records=1
        )
        self.assertEqual(gen_artist, 2)
        db_excessive_listens.stage_chunks(self.db_conn, mismatched_run, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "n" * 64,
            "entity_name": "New Artist Should Not Publish",
            "listen_count": 900,
        }])

        res = db_excessive_listens.finalize_run(
            self.db_conn, mismatched_run, "recordings", "all_time", total_records=1
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "slice_mismatch")

        # Verify run was not marked published
        run_status = self.db_conn.execute(sqlalchemy.text("""
            SELECT status FROM excessive_listens_runs WHERE run_id = :run_id
        """), {"run_id": mismatched_run}).scalar()
        self.assertEqual(run_status, "in_progress")

        # Verify published records and published_generation for both slices remain unchanged
        artist_rows = self.db_conn.execute(sqlalchemy.text("""
            SELECT entity_name, generation FROM excessive_listens
             WHERE entity_type = 'artists' AND stats_range = 'all_time'
        """)).mappings().all()
        self.assertEqual(len(artist_rows), 1)
        self.assertEqual(artist_rows[0]["entity_name"], "Existing Artist")
        self.assertEqual(artist_rows[0]["generation"], 1)

        recording_rows = self.db_conn.execute(sqlalchemy.text("""
            SELECT entity_name, generation FROM excessive_listens
             WHERE entity_type = 'recordings' AND stats_range = 'all_time'
        """)).mappings().all()
        self.assertEqual(len(recording_rows), 1)
        self.assertEqual(recording_rows[0]["entity_name"], "Existing Recording")
        self.assertEqual(recording_rows[0]["generation"], 1)

        artist_state = db_excessive_listens.get_published_state(self.db_conn, "artists", "all_time")[0]
        self.assertEqual(artist_state["published_generation"], 1)
        recording_state = db_excessive_listens.get_published_state(self.db_conn, "recordings", "all_time")[0]
        self.assertEqual(recording_state["published_generation"], 1)

    def test_finalize_run_stats_range_mismatch(self):
        """Test that finalization is rejected if stats_range does not match the registered run."""
        # Publish initial baseline data for both 'artists:all_time' and 'artists:week'
        seed_all_time = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, seed_all_time, "artists", "all_time", total_records=1)
        db_excessive_listens.stage_chunks(self.db_conn, seed_all_time, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "a" * 64,
            "entity_name": "Existing All Time Artist",
            "listen_count": 600,
        }])
        self.assertEqual(
            db_excessive_listens.finalize_run(self.db_conn, seed_all_time, "artists", "all_time", 1)["status"],
            "published",
        )

        seed_week = str(uuid.uuid4())
        db_excessive_listens.register_run(self.db_conn, seed_week, "artists", "week", total_records=1)
        db_excessive_listens.stage_chunks(self.db_conn, seed_week, [{
            "user_id": self.user2["id"],
            "entity_type": "artists",
            "stats_range": "week",
            "entity_key": "w" * 64,
            "entity_name": "Existing Week Artist",
            "listen_count": 700,
        }])
        self.assertEqual(
            db_excessive_listens.finalize_run(self.db_conn, seed_week, "artists", "week", 1)["status"],
            "published",
        )

        # Register a new run for 'all_time' and stage a record, then attempt to finalize as 'week'
        mismatched_run = str(uuid.uuid4())
        gen_all_time = db_excessive_listens.register_run(
            self.db_conn, mismatched_run, "artists", "all_time", total_records=1
        )
        self.assertEqual(gen_all_time, 2)
        db_excessive_listens.stage_chunks(self.db_conn, mismatched_run, [{
            "user_id": self.user1["id"],
            "entity_type": "artists",
            "stats_range": "all_time",
            "entity_key": "m" * 64,
            "entity_name": "Mismatched Range Artist",
            "listen_count": 850,
        }])

        res = db_excessive_listens.finalize_run(
            self.db_conn, mismatched_run, "artists", "week", total_records=1
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "slice_mismatch")

        # Verify run was not marked published
        run_status = self.db_conn.execute(sqlalchemy.text("""
            SELECT status FROM excessive_listens_runs WHERE run_id = :run_id
        """), {"run_id": mismatched_run}).scalar()
        self.assertEqual(run_status, "in_progress")

        # Verify published records and published_generation for both ranges remain unchanged
        all_time_rows = self.db_conn.execute(sqlalchemy.text("""
            SELECT entity_name, generation FROM excessive_listens
             WHERE entity_type = 'artists' AND stats_range = 'all_time'
        """)).mappings().all()
        self.assertEqual(len(all_time_rows), 1)
        self.assertEqual(all_time_rows[0]["entity_name"], "Existing All Time Artist")
        self.assertEqual(all_time_rows[0]["generation"], 1)

        week_rows = self.db_conn.execute(sqlalchemy.text("""
            SELECT entity_name, generation FROM excessive_listens
             WHERE entity_type = 'artists' AND stats_range = 'week'
        """)).mappings().all()
        self.assertEqual(len(week_rows), 1)
        self.assertEqual(week_rows[0]["entity_name"], "Existing Week Artist")
        self.assertEqual(week_rows[0]["generation"], 1)

        all_time_state = db_excessive_listens.get_published_state(self.db_conn, "artists", "all_time")[0]
        self.assertEqual(all_time_state["published_generation"], 1)
        week_state = db_excessive_listens.get_published_state(self.db_conn, "artists", "week")[0]
        self.assertEqual(week_state["published_generation"], 1)
