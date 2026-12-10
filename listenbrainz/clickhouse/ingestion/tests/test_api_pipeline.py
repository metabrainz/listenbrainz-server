import time
from uuid import uuid4

from sqlalchemy import text

from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.tests.integration import ListenAPIIntegrationTestCase


class APIIngestionTest(ListenAPIIntegrationTestCase):
    def submit_and_wait_for_listen_writer(self, title, played):
        response = self.send_data({"listen_type": "single", "payload": [{
            "listened_at": played, "track_metadata": {"artist_name": "Artist", "track_name": title},
        }]})
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            row = self.listens_conn.execute(text("""
                SELECT recording_msid::text, (extract(epoch FROM created) * 1000000)::bigint FROM listen
                 WHERE user_id = :user AND listened_at = to_timestamp(:played) AND data->>'track_name' = :title
            """), {"user": self.user["id"], "played": played, "title": title}).one_or_none()
            if row is not None:
                return row
            time.sleep(0.25)
        self.fail("The listen writer did not commit the submitted play to PostgreSQL")

    def assert_effective_listens(self, msid, played, expected):
        deadline = time.monotonic() + 30
        rows = None
        while time.monotonic() < deadline:
            # On a fresh database the writers create the view when they start.
            if self.clickhouse.command("EXISTS TABLE effective_listens"):
                rows = self.clickhouse.query("""
                    SELECT recording_name, toString(recording_mbid), toUnixTimestamp64Micro(created)
                      FROM effective_listens
                     WHERE user_id = {user:UInt32} AND listened_at = fromUnixTimestamp({played:UInt32})
                       AND recording_msid = {msid:UUID}
                """, parameters={"user": self.user["id"], "played": played, "msid": msid}).result_rows
                if rows == expected:
                    return
            time.sleep(0.25)
        self.assertEqual(rows, expected, "Timed out waiting for effective_listens")

    def test_submit_delete_and_resubmit(self):
        """Follow one play from the submission API through the live workers to ClickHouse.

        Deleting the user's history hides the first submission. Submitting the same play again
        restores it with its new creation time and the MusicBrainz mapping added in between.
        """
        with self.app.app_context():
            self.clickhouse = ClickHouseConnection.from_config().connect()
        self.addCleanup(self.clickhouse.close)

        played = 1_744_000_000
        title = f"Track {uuid4().hex}"
        msid, original = self.submit_and_wait_for_listen_writer(title, played)
        self.assert_effective_listens(msid, played, [(title, None, original)])

        self.temporary_login(self.user["login_id"])
        self.assert200(self.client.post(self.custom_url_for("settings.delete_listens")))
        self.assert_effective_listens(msid, played, [])

        mbid = str(uuid4())
        self.listens_conn.execute(text("""
            INSERT INTO mapping.mbid_manual_mapping (user_id, recording_msid, recording_mbid)
                 VALUES (:user, :msid, :mbid)
        """), {"user": self.user["id"], "msid": msid, "mbid": mbid})
        self.listens_conn.execute(text("""
            INSERT INTO mapping.mb_metadata_cache
                        (recording_mbid, recording_id, artist_mbids, artist_ids,
                         recording_data, artist_data, tag_data, release_data)
                 VALUES (:mbid, 1, '{}', '{}', '{"name": "Mapped track"}',
                         '{"artist_credit_id": 4, "name": "Mapped artist"}', '{}', '{}')
        """), {"mbid": mbid})
        self.listens_conn.commit()

        resubmitted_msid, resubmitted = self.submit_and_wait_for_listen_writer(title, played)
        self.assertEqual(resubmitted_msid, msid)
        self.assertGreater(resubmitted, original)
        self.assert_effective_listens(msid, played, [("Mapped track", mbid, resubmitted)])
