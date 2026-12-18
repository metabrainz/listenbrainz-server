from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ListensTestCase


class TopEntitiesTestCase(ListensTestCase):
    def test_ranking_reads_the_daily_counts_once(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, release_name, recording_name) VALUES
            (1, '2024-01-15', 'Artist', 'Album', 'Song'), (1, '2024-01-16', 'Artist', 'Album', 'SONG')
        """)
        self.store_listens()
        for stat, view in (("artists", "user_artist_stats_daily_live"),
                           ("release_groups", "user_release_group_stats_daily_live"),
                           ("recordings", "user_recording_stats_daily_live")):
            with self.subTest(stat=stat):
                _, batch, _ = functions[f"clickhouse.{stat}"](["all_time"])
                self.assertEqual([row["listen_count"] for row in batch["data"][0]["data"]], [2])

                # Only the temporary table should read the two daily rows. The label join reuses its result.
                self.client.command("SYSTEM FLUSH LOGS query_log")
                reads = self.client.query("""
                    SELECT query_kind, read_rows FROM system.query_log
                     WHERE type = 'QueryFinish' AND current_database = currentDatabase() AND read_rows > 0
                       AND has(tables, concat(currentDatabase(), '.', {view:String}))
                """, parameters={"view": view}).result_rows
                self.assertEqual(reads, [("Create", 2)])
