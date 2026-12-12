from unittest.mock import patch
from uuid import uuid4

import requests
from brainzutils.ratelimit import set_rate_limits

from listenbrainz.clickhouse.result_consumer.handlers import RetryClickHouseResult, get_handler
from listenbrainz.db import couchdb, user as db_user
from listenbrainz.tests.integration import IntegrationTestCase


class ClickHouseStatsPublicationTestCase(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        set_rate_limits(5000, 50000, 10)
        self.enterContext(patch.dict(self.app.config, PREFER_CLICKHOUSE_STATS=True))
        self.enterContext(patch.object(couchdb, "_database_prefix", f"test_{uuid4().hex}_"))
        self.addCleanup(self.clean_databases)
        self.user = db_user.get_or_create(self.db_conn, 1, "test-listener")
        self.url = self.custom_url_for("stats_api_v1.get_artist", user_name=self.user["musicbrainz_id"])
        self.prefix = "clickhouse_artists_all_time_"

    def clean_databases(self):
        for database in couchdb.list_databases(""):
            requests.delete(couchdb._get_database_url(database)).raise_for_status()

    def publish(self, run_id, suffix, **fields):
        message = {"type": f"clk_artists{suffix}", "stats_range": "all_time", "run_id": run_id, **fields}
        get_handler(message["type"])(message)

    def batch(self, run_id, user_id, count, epoch, **fields):
        row = {"user_id": user_id, "count": 1, "data": [
            {"artist_name": "Test Artist", "artist_mbid": None, "listen_count": count},
        ]}
        self.publish(run_id, "", epoch=epoch, from_ts=0, to_ts=10, data=[row], **fields)

    def test_upgrade_keeps_legacy_report_until_the_first_completed_replacement(self):
        legacy = "20261212000000000000-00000000000000000001"
        replacement = "20261212000000000000-00000000000000000002-v2"
        empty = "20261212000000000000-00000000000000000003-v2"
        user_id = self.user["id"]
        self.publish(legacy, "_start")
        self.batch(legacy, user_id, 17, epoch=1)
        self.publish(legacy, "_end")
        legacy_response = self.client.get(self.url)
        self.assert200(legacy_response)
        self.assertEqual(legacy_response.json["payload"]["source"], "clickhouse")
        self.assertIsNone(couchdb.fetch_exact_data(self.prefix + legacy, couchdb.STATS_COMPLETE_DOCUMENT))

        self.publish(replacement, "_start")
        self.assertEqual(self.client.get(self.url).data, legacy_response.data)
        self.batch(replacement, user_id, 21, epoch=2, batch_index=0)
        self.batch(replacement, user_id, 21, epoch=2, batch_index=0)
        with self.assertRaises(RetryClickHouseResult):
            self.publish(replacement, "_end", batch_count=2)
        with self.assertRaises(RetryClickHouseResult):
            self.batch(replacement, user_id, 22, epoch=3, incremental=True)
        self.assertEqual(self.client.get(self.url).data, legacy_response.data)
        self.batch(replacement, user_id + 1, 1, epoch=2, batch_index=1)
        self.assertEqual(self.client.get(self.url).data, legacy_response.data)
        self.publish(replacement, "_end", batch_count=2)

        completed = self.client.get(self.url)
        self.assert200(completed)
        self.assertEqual(completed.json["payload"]["artists"][0]["listen_count"], 21)
        self.assertEqual(couchdb.list_databases(self.prefix), [self.prefix + replacement])
        doc = couchdb.fetch_exact_data(self.prefix + replacement, str(user_id))
        self.publish(replacement, "_start")
        self.batch(replacement, user_id, 21, epoch=2, batch_index=0)
        self.publish(replacement, "_end", batch_count=2)
        self.assertEqual(self.client.get(self.url).data, completed.data)
        self.assertEqual(couchdb.fetch_exact_data(self.prefix + replacement, str(user_id))["_rev"], doc["_rev"])

        self.publish(empty, "_start")
        self.assertEqual(self.client.get(self.url).data, completed.data)
        self.publish(empty, "_end", batch_count=0)
        self.publish(replacement, "_start")
        self.batch(replacement, user_id, 21, epoch=2, batch_index=0)
        self.publish(replacement, "_end", batch_count=2)
        self.assertEqual(couchdb.list_databases(self.prefix), [self.prefix + empty])
        self.assertEqual(self.client.get(self.url).status_code, 204)
