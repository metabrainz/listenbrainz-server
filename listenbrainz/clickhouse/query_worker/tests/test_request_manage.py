from click.testing import CliRunner
from sqlalchemy import text

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import jobs, request_manage
from listenbrainz.webserver import create_app, db_conn
from listenbrainz.webserver.testing import ServerTestCase


class ClickHouseRequestManageTestCase(ServerTestCase):

    @classmethod
    def create_app(cls):
        app = create_app()
        app.config["TESTING"] = True
        return app

    def setUp(self):
        super().setUp()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db_conn.execute(text("DELETE FROM clickhouse_query_jobs"))
        db_conn.commit()

    def tearDown(self):
        db_conn.rollback()
        db_conn.execute(text("DELETE FROM clickhouse_query_jobs"))
        db_conn.commit()
        self.ctx.pop()
        super().tearDown()

    def test_popularity_queues_one_job_for_all_tables(self):
        for flags in ([], ["--incremental"]):
            result = CliRunner().invoke(request_manage.cli, ["popularity", *flags])
            self.assertEqual(result.exit_code, 0, result.output)
            job = jobs.claim_job()
            self.assertEqual(job.query, "clickhouse.popularity")
            self.assertEqual(job.params, {"incremental": "--incremental" in flags})
            self.assertIsNone(jobs.claim_job())

    def test_cron_refresh_popularity_includes_recent_changes(self):
        result = CliRunner().invoke(request_manage.cli, ["cron_refresh_popularity"])
        self.assertEqual(result.exit_code, 0, result.output)
        maintenance, refresh = jobs.claim_job(), jobs.claim_job()
        self.assertEqual((maintenance.query, maintenance.params), ("clickhouse.maintain_live_stats", {}))
        self.assertEqual((refresh.query, refresh.params), ("clickhouse.popularity", {"incremental": True}))
        self.assertIsNone(jobs.claim_job())

    def test_select_sitewide_reports_and_ranges(self):
        result = CliRunner().invoke(request_manage.cli, [
            "sitewide_stats", "--range", "week", "--range", "month", "--stat", "recordings", "--stat", "releases"
        ])
        self.assertEqual(result.exit_code, 0, result.output)
        job = jobs.claim_job()
        self.assertEqual(job.query, "clickhouse.sitewide_stats")
        self.assertEqual(job.params, {"stats_ranges": ["week", "month"], "stats": ["recordings", "releases"]})
        self.assertIsNone(jobs.claim_job())

    def test_cron_refresh_sitewide_stats_queues_a_single_job(self):
        result = CliRunner().invoke(request_manage.cli, ["cron_refresh_sitewide_stats"])
        self.assertEqual(result.exit_code, 0, result.output)
        job = jobs.claim_job()
        self.assertEqual((job.query, job.params), ("clickhouse.sitewide_stats", {}))
        self.assertIsNone(jobs.claim_job())

    def test_entity_listener_selection(self):
        for options, entities, ranges in [
            ([], ["artists", "release_groups"], ALLOWED_STATISTICS_RANGE),
            (["--entity", "release_groups", "--range", "week", "--range", "month"],
             ["release_groups"], ["week", "month"]),
        ]:
            result = CliRunner().invoke(request_manage.cli, ["entity_listeners", *options])
            self.assertEqual(result.exit_code, 0, result.output)
            job = jobs.claim_job()
            self.assertEqual(job.query, "clickhouse.entity_listeners")
            self.assertEqual(job.params, {"entities": entities, "stats_ranges": ranges})
            self.assertIsNone(jobs.claim_job())

    def test_cron_refresh_live_stats_queues_maintenance_before_incremental_refreshes(self):
        result = CliRunner().invoke(request_manage.cli, ["cron_refresh_live_stats"])
        self.assertEqual(result.exit_code, 0, result.output)

        claimed = []
        while job := jobs.claim_job():
            claimed.append((job.query, job.params))
        refresh = {"stats_ranges": ALLOWED_STATISTICS_RANGE, "incremental": True}
        self.assertEqual(claimed, [
            ("clickhouse.maintain_live_stats", {}),
            ("clickhouse.artists", refresh),
            ("clickhouse.artist_map", refresh),
            ("clickhouse.release_groups", refresh),
            ("clickhouse.recordings", refresh),
            ("clickhouse.daily_activity", refresh),
            ("clickhouse.listening_activity", refresh),
            ("clickhouse.era_activity", refresh),
            ("clickhouse.artist_evolution_activity", refresh),
            ("clickhouse.genre_activity", refresh),
        ])

    def test_year_in_music_queues_one_job(self):
        result = CliRunner().invoke(request_manage.cli, ["year_in_music", "--year", "2024",
                                                        "--stat", "total_listen_count"])
        self.assertEqual(result.exit_code, 0, result.output)
        job = jobs.claim_job()
        self.assertEqual(job.query, "clickhouse.year_in_music")
        self.assertEqual(job.params, {"year": 2024, "stats": ["total_listen_count"]})
        self.assertIsNone(jobs.claim_job())
