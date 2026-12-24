from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.db import couchdb


MAPPED = "abcdef12-1111-2222-3333-000000000000"
UNKNOWN = "00000000-0000-0000-0000-000000000000"
EMPTY_NAME = "12345678-1111-2222-3333-000000000001"


class ArtistsTestCase(ActivityTestCase):
    query_name = "clickhouse.artists"

    mb_artists = [(17, MAPPED, "Björk"), (23, EMPTY_NAME, "")]

    @freeze_time("2024-02-01 12:00")
    def test_artist_identity_and_range_boundaries(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (1, '2024-01-01', 'credit', ['%s','%s']),
            (1, '2024-01-15', 'another credit', ['%s','%s']),
            (1, '2024-01-15', 'BJÖRK', []), (1, '2024-01-15', 'Björk', []),
            (1, '2024-01-15', 'credit', []),
            (1, '2024-01-15', 'fallback', ['%s']), (2, '2024-02-01', '', []),
            (3, '2024-02-01 00:00:00.001', 'later', []), (4, '2024-02-02', 'tomorrow', [])
        """ % (MAPPED, UNKNOWN, MAPPED, MAPPED, EMPTY_NAME))
        messages = self.refresh(["month", "this_month", "all_time"])
        batches = [m for m in messages if m["type"] == "clk_artists"]
        self.assertEqual([batch["stats_range"] for batch in batches], ["month", "this_month", "all_time"])
        january, february, all_time = batches
        self.assertEqual(january["to_ts"], february["from_ts"])
        self.assertEqual(january["to_ts"], 1706745600)  # February 1 00:00 UTC
        self.assertEqual(all_time["to_ts"], 1706832000)  # February 2 00:00 UTC
        self.assertEqual({row["user_id"] for row in january["data"]}, {1})
        self.assertEqual({row["user_id"] for row in february["data"]}, {2, 3})
        self.assertEqual({row["user_id"] for row in all_time["data"]}, {1, 2, 3})
        self.assertEqual(couchdb.fetch_exact_data(self.database_for(february), "2")["data"], [])
        for batch in (january, all_time):
            db = self.database_for(batch)
            doc = couchdb.fetch_exact_data(db, "1")
            self.assertEqual(doc["count"], 4)
            self.assertEqual(doc["data"], [
                {"artist_name": "Björk", "artist_mbid": MAPPED, "listen_count": 3},
                {"artist_name": "BJÖRK", "artist_mbid": None, "listen_count": 2},
                {"artist_name": "credit", "artist_mbid": UNKNOWN, "listen_count": 1},
                {"artist_name": "credit", "artist_mbid": None, "listen_count": 1},
            ])

    def test_month_uses_job_date_when_imports_lag(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES
            (1, '2024-01-31 23:59:59.999', 'January'), (2, '2024-04-02', 'future')
        """)
        with freeze_time("2024-02-10"):
            _, january, _ = self.refresh(["month"])
            self.assertEqual([row["user_id"] for row in january["data"]], [1])
        metadata_reads = self.finished_queries("Select", "artist_metadata_live")
        self.assertGreater(metadata_reads, 0)
        self.delete_listens("user_id = 2")
        with freeze_time("2024-02-11"):
            self.assertEqual(self.refresh(["month"], incremental=True), [])
            self.assertEqual(self.finished_queries("Select", "artist_metadata_live"), metadata_reads)
        with freeze_time("2024-03-01"):
            _, end = self.refresh(["month"], incremental=True)
            self.assertTrue(end["type"].endswith("_end"))
            self.assertEqual(self.client.command("""
                SELECT from_ts FROM stats_publications FINAL WHERE stat = 'artists' AND stats_range = 'month'
            """), january["to_ts"])
            self.assertIsNone(couchdb.fetch_clickhouse_stats("clickhouse_artists_month_", 1))

    @freeze_time("2024-02-10")
    def test_full_refresh_reads_the_users_with_counts_in_the_range(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES
            (1, '2024-01-31 23:59:59', 'January'), (2, '2024-02-01', 'First day'),
            (3, '2024-02-02', 'Deleted'), (4, '2024-02-10 23:59:59', 'Today'), (5, '2024-02-11', 'Tomorrow')
        """)
        # Keep the older positive count for user 3 until both queries have run.
        self.client.command("SYSTEM STOP MERGES listen_stat_artists_counts")
        self.addCleanup(self.client.command, "SYSTEM START MERGES listen_stat_artists_counts")
        self.store_listens()
        self.delete_listens("user_id = 3")
        _, batch, _ = self.refresh(["this_month"])
        self.assertEqual([row["user_id"] for row in batch["data"]], [2, 4])

        # Ranking filters the dates again, so check the candidate query itself. Only users 2, 3 and 4 qualify.
        self.client.command("SYSTEM FLUSH LOGS query_log")
        candidates = self.client.query("""
            SELECT result_rows FROM system.query_log
             WHERE type = 'QueryFinish' AND current_database = currentDatabase() AND query_kind = 'Select'
               AND tables = [concat(currentDatabase(), '.listen_stat_artists_counts')]
        """).result_rows
        self.assertEqual(candidates, [(3,)])

    def test_invalid_ranked_artist_does_not_pull_in_next_artist(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name)
            SELECT 1, toDateTime('2024-01-01'), if(number < 3, '', toString(number)) FROM numbers(1004)
        """)
        database = self.database_for(self.refresh(["all_time"])[-1])
        doc = couchdb.fetch_exact_data(database, "1")
        self.assertEqual(doc["count"], 1001)
        ranked_names = sorted((str(i) for i in range(3, 1004)), reverse=True)
        self.assertEqual([row["artist_name"] for row in doc["data"]], ranked_names[:999])

    def test_mbid_lookup_and_grouping_use_uuid_value(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (1, '2024-01-01', 'credit', ['%s']), (1, '2024-01-02', 'credit', ['%s'])
        """ % (MAPPED, MAPPED.upper()))
        database = self.database_for(self.refresh(["all_time"])[-1])
        doc = couchdb.fetch_exact_data(database, "1")
        self.assertEqual(doc["count"], 1)
        self.assertEqual(doc["data"], [{"artist_name": "Björk", "artist_mbid": MAPPED, "listen_count": 2}])

    def test_materialized_ids_and_signed_counts(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids) VALUES
            (5, '2024-01-01', 'credit', ['%s', '%s']),
            (5, '2024-01-01 11:00:00', 'CREDIT', []),
            (5, '2024-01-01 12:00:00', 'credit', []),
            (5, '2024-01-01 12:00:00', 'credit', ['%s'])
        """ % (MAPPED, MAPPED, UNKNOWN))
        self.store_listens()
        rows = self.client.query("""
            SELECT artist_id, artist_mbid, sum(listen_count)
              FROM user_artist_stats_daily_live
              JOIN (SELECT artist_id, min(artist_mbid) AS artist_mbid FROM artist_metadata_live GROUP BY artist_id)
                   AS labels
             USING (artist_id)
             GROUP BY artist_id, artist_mbid ORDER BY artist_id
        """).result_rows
        self.assertEqual(rows[0], (17, MAPPED, 2))
        self.assertEqual(sorted((mbid, n) for _, mbid, n in rows[1:]),
                         [("", 2), (UNKNOWN, 1)])
        self.assertTrue(all(row[0] >= 2**127 for row in rows[1:]))
        self.assertNotEqual(rows[1][0], rows[2][0])

    def test_unmapped_spelling_is_shared_across_users(self):
        for user_id, name in [(1, 'Björk'), (2, 'BJÖRK')]:
            self.client.command("""
                INSERT INTO listens (user_id, listened_at, artist_name)
                VALUES ({user_id:UInt32}, '2024-02-01', {name:String})
            """, parameters={"user_id": user_id, "name": name})
        self.assertEqual(tuple(self.client.query("SELECT * FROM user_artist_stats_daily_live LIMIT 0").column_names),
                         ("user_id", "day", "artist_id", "listen_count"))
        database = self.database_for(self.refresh(["all_time"])[-1])
        for user_id in ("1", "2"):
            self.assertEqual(couchdb.fetch_exact_data(database, user_id)["data"],
                             [{"artist_name": "BJÖRK", "artist_mbid": None, "listen_count": 1}])

    def test_unmapped_greek_final_sigma(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES
            (1, '2024-02-01', 'ΝΙΚΟΣ'), (1, '2024-02-02', 'νικος'), (1, '2024-02-02', 'νικοσ')
        """)
        database = self.database_for(self.refresh(["all_time"])[-1])
        doc = couchdb.fetch_exact_data(database, "1")
        self.assertEqual(doc["count"], 2)
        self.assertEqual(doc["data"], [
            {"artist_name": "ΝΙΚΟΣ", "artist_mbid": None, "listen_count": 2},
            {"artist_name": "νικοσ", "artist_mbid": None, "listen_count": 1},
        ])

    def test_missing_label_aborts_refresh(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES (1, '2024-02-01', 'Artist')
        """)
        self.store_listens()
        self.client.command("TRUNCATE TABLE artist_metadata_live")
        with self.assertRaisesRegex(RuntimeError, "Missing artist metadata"):
            self.refresh(["all_time"])
