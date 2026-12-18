import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text

from listenbrainz.clickhouse.ingestion import backfill, changes, storage
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.clickhouse.ingestion.tests.test_listens import backfilled, live_listen
from listenbrainz.db.listens import create_test_listens_connect_strings


class BackfillTest(IngestionTestCase):
    def test_upgrade_preserves_live_mappings_and_deletions(self):
        # Before backfill support, live listens had version 0 and deletions had version 1.
        self.client.command(f"ALTER TABLE {changes.EVENTS} MODIFY COLUMN version UInt8 MATERIALIZED deleted")
        self.client.command(f"ALTER TABLE {changes.EVENTS} DROP COLUMN backfilled")
        live = live_listen()
        deleted = dict(live, user_id=19)
        self.client.insert(changes.EVENTS, [backfilled(live)], column_names=changes.PAYLOAD_COLUMNS)
        storage.insert_deletions(self.client, [dict(deleted, kind="delete")])

        storage.ensure_ingestion_schema(self.client)
        changes.store_listens(self.client, [backfilled(dict(live, recording_name="historical"))], backfilled=True)
        storage.insert_listens(self.client, [deleted])
        storage.ensure_ingestion_schema(self.client)
        self.assertEqual(self.client.query("SELECT user_id, recording_name FROM effective_listens").result_rows,
                         [(live["user_id"], live["recording_name"])])

    def test_second_worker_cannot_start_during_version_upgrade(self):
        storage.insert_listens(self.client, [live_listen()])
        self.client.command(f"SYSTEM STOP MERGES {changes.EVENTS}")
        self.addCleanup(self.client.command, f"SYSTEM START MERGES {changes.EVENTS}")
        self.client.command(f"ALTER TABLE {changes.EVENTS} MATERIALIZE COLUMN version", settings={"mutations_sync": 0})
        with self.assertRaisesRegex(RuntimeError, "Retry after"):
            storage.ensure_ingestion_schema(self.client)

    def test_live_listen_keeps_its_mapping_over_a_backfilled_copy(self):
        row = dict(live_listen(), recording_name="live")
        historical = dict(row, recording_name="historical")

        def backfill_listens(*rows):
            changes.store_listens(self.client, [backfilled(row) for row in rows], backfilled=True)
        storage.insert_listens(self.client, [row])
        backfill_listens(historical, dict(historical, user_id=19))
        storage.insert_listens(self.client, [dict(row, user_id=19)])
        self.assertEqual(self.client.query("SELECT recording_name FROM effective_listens ORDER BY user_id").result_rows,
                         [("live",), ("live",)])
        storage.insert_deletions(self.client, [dict(row, kind="delete")])
        backfill_listens(historical)
        self.assertEqual(self.client.query("SELECT user_id FROM effective_listens").result_rows, [(19,)])

    def test_submitted_mbids_are_kept_only_in_forms_postgresql_reads(self):
        mbid = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
        compact = mbid.replace("-", "")
        readable = [mbid, mbid.upper(), "{" + mbid + "}", compact, "{" + compact + "}",
                    "-".join(compact[i:i + 4] for i in range(0, 32, 4))]
        # Casting any of these would fail the whole page.
        malformed = ["bad", "", "{" + mbid, mbid + "}", mbid[:-1], " " + mbid, mbid + "\n", mbid + "-",
                     mbid.replace("-", "--", 1), "urn:uuid:" + mbid, None]
        engine = create_engine(create_test_listens_connect_strings()["DB_CONNECT"])
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            for value in readable + malformed:
                with self.subTest(value=value):
                    self.assertEqual(conn.execute(text(f"SELECT {backfill._mbid('CAST(:value AS TEXT)')}"),
                                                  {"value": value}).scalar_one(),
                                     mbid if value in readable else None)
            credits = conn.execute(text(f"SELECT {backfill._submitted_mbids('CAST(:value AS JSONB)')}"),
                                   {"value": json.dumps([mbid.upper(), "bad", 5, None, [mbid], compact])}).scalar_one()
            self.assertEqual(credits, [mbid, mbid])
            for not_a_list in ('"' + mbid + '"', "null", "{}"):
                with self.subTest(credits=not_a_list):
                    self.assertEqual(conn.execute(text(f"SELECT {backfill._submitted_mbids('CAST(:value AS JSONB)')}"),
                                                  {"value": not_a_list}).scalar_one(), [])

    def test_resume_after_sink_commit_and_mixed_order_cursor(self):
        source = create_test_listens_connect_strings()["DB_CONNECT"]
        engine = create_engine(source)
        self.addCleanup(engine.dispose)
        user = 2_000_000_000

        msids = [str(uuid4()) for _ in range(5)]
        mbid, artist_mbid = str(uuid4()), str(uuid4())

        def clean():
            with engine.begin() as conn:
                conn.exec_driver_sql("DELETE FROM listen WHERE user_id = %s", (user,))
                conn.exec_driver_sql("DELETE FROM mapping.mbid_manual_mapping WHERE user_id = %s", (user,))
                conn.exec_driver_sql("DELETE FROM mapping.mb_metadata_cache WHERE recording_mbid = %s", (mbid,))
        self.addCleanup(clean)

        start = datetime(2023, 1, 1, tzinfo=timezone.utc)
        with engine.begin() as conn:
            for offset, msid in zip((0, 0, 1, 1, 2), msids):
                # Old submissions can carry malformed MBIDs.
                conn.exec_driver_sql("""
                    INSERT INTO listen (user_id, listened_at, recording_msid, data)
                    VALUES (%s, %s, %s, '{"artist_name": "artist", "track_name": "track",
                                         "additional_info": {"recording_mbid": "bad", "artist_mbids": ["bad"]}}')
                """, (user, start + timedelta(microseconds=offset), msid))
            # The user mapped one listen, which takes its metadata from the cached recording.
            conn.exec_driver_sql("""
                INSERT INTO mapping.mbid_manual_mapping (user_id, recording_msid, recording_mbid)
                     VALUES (%s, %s, %s)
            """, (user, msids[2], mbid))
            conn.exec_driver_sql("""
                INSERT INTO mapping.mb_metadata_cache
                            (recording_mbid, recording_id, artist_mbids, artist_ids,
                             recording_data, artist_data, tag_data, release_data)
                     VALUES (%s, 987654321, ARRAY[%s]::uuid[], ARRAY[1], '{"name": "Mapped track"}',
                             '{"artist_credit_id": 4, "name": "Mapped artist"}', '{}', '{}')
            """, (mbid, artist_mbid))
            partition = conn.exec_driver_sql("SELECT tableoid::regclass::text FROM listen WHERE user_id = %s LIMIT 1",
                                             (user,)).scalar_one()
        with engine.connect() as conn:
            lsn = conn.exec_driver_sql("SELECT pg_current_wal_lsn()::text").scalar_one()
        self.enterContext(patch.object(backfill.ClickHouseConnection, "from_config", return_value=self.connection))

        def run(boundary=lsn, **kwargs):
            return backfill.run_backfill({"SQLALCHEMY_LISTENS_URI": source}, boundary, (partition,), page_size=1, **kwargs)

        self.assertEqual(run(status=True), [(partition, 0, False)])
        self.assertFalse(self.client.command(f"EXISTS TABLE {backfill.CHECKPOINTS}"))
        self.assertIn(partition, backfill.source_partitions(engine, lsn))
        with self.assertRaisesRegex(ValueError, "WAL position"):
            backfill.read_page(engine, partition, "FFFFFFFF/FFFFFFFF", backfill.NOT_STARTED, 1)

        real_store = backfill.store_listens

        def interrupted(client, rows, *, backfilled):
            real_store(client, rows, backfilled=backfilled)
            raise RuntimeError("interrupted before checkpoint")
        with patch.object(backfill, "store_listens", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                run()
        self.assertEqual(run(status=True), [(partition, 0, False)])
        self.assertEqual(run(max_pages=1), [(partition, 1, False)])
        final = run()
        self.assertTrue(final[0][2])
        padded_lsn = "/".join(f"{int(part, 16):08x}" for part in lsn.split("/"))
        self.assertEqual(run(padded_lsn, status=True), final)
        self.assertEqual(run(), final)
        result = self.client.query("""
            SELECT count(), uniqExact(listened_at) FROM effective_listens WHERE user_id = {user:UInt32}
        """, parameters={"user": user}).first_row
        self.assertEqual(tuple(result), (5, 3))
        stored = self.client.query("""
            SELECT toString(recording_msid), artist_name, recording_name, artist_credit_id,
                   arrayMap(x -> toString(x), artist_credit_mbids), toString(recording_mbid)
              FROM effective_listens WHERE user_id = {user:UInt32}
        """, parameters={"user": user}).result_rows
        self.assertEqual({row[0]: row[1:] for row in stored}, {
            msid: ("Mapped artist", "Mapped track", 4, [artist_mbid], mbid) if msid == msids[2]
            else ("artist", "track", None, [], None)
            for msid in msids
        })
