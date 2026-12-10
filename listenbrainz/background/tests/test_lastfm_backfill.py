import math
from collections import Counter
from datetime import datetime, timezone
from unittest.mock import patch

import requests_mock
from sqlalchemy import text

import listenbrainz.db.user as db_user
import listenbrainz.webserver
from data.model.external_service import ExternalServiceType
from listenbrainz.background.background_tasks import cancel_imports
from listenbrainz.background.listens_importer.lastfm_backfill import backfill_chunk
from listenbrainz.db import external_service_oauth as db_oauth, listens_importer
from listenbrainz.db.testing import DatabaseTestCase
from listenbrainz.listens_importer.lastfm import LastfmImporter

API_URL = "https://ws.audioscrobbler.com/2.0/"
# 1203 scrobbles, more than backfill_page_threshold pages; four share the hand-off boundary second (indices
# 999-1002), so one is imported live and the rest only reach the backfill through the boundary + 1 overlap
HISTORY = sorted([1_600_000_000 + i * 60 for i in range(1200)] + [1_600_000_000 + 200 * 60] * 3, reverse=True)


def fake_recent_tracks(request, context):
    """ A Last.fm user.getrecenttracks over HISTORY: newest first, scrobbles at `to` left out as Last.fm does. """
    qs = request.qs
    lo, hi, page = int(qs["from"][0]), int(qs["to"][0]), int(qs["page"][0])
    in_window = [ts for ts in HISTORY if lo <= ts < hi]
    items = in_window[(page - 1) * 200:page * 200]
    return {"recenttracks": {
        "@attr": {"totalPages": str(math.ceil(len(in_window) / 200)), "page": str(page)},
        "track": [{"name": f"track {ts}", "artist": {"#text": "artist"}, "album": {"#text": ""}, "date": {"uts": str(ts)}}
                  for ts in items],
    }}


class LastfmBackfillTestCase(DatabaseTestCase):

    def setUp(self):
        super().setUp()
        self.app = listenbrainz.webserver.create_app()
        self.app.config["TESTING"] = True
        self.app.config["LASTFM_API_KEY"] = "test_api_key"
        self.app.config["LASTFM_API_URL"] = API_URL
        self.user = db_user.get_or_create(self.db_conn, 1, "backfiller")
        self.connect()
        self.submitted = []
        patcher = patch("listenbrainz.listens_importer.base.insert_payload",
                        side_effect=lambda listens, *args, **kwargs: self.submitted.extend(listens))
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, external_user_id="lastfm_backfiller", latest_listened_at=None):
        db_oauth.save_token(self.db_conn, user_id=self.user["id"], service=ExternalServiceType.LASTFM, access_token=None,
                            refresh_token=None, token_expires_ts=None, record_listens=True, scopes=[],
                            external_user_id=external_user_id, latest_listened_at=latest_listened_at)

    def resave_settings(self):
        """ Save the Last.fm settings again, as the form does: same account, import from the current cursor. """
        self.connect(latest_listened_at=datetime.fromtimestamp(self.latest_listened_at(), timezone.utc))

    def backfill_tasks(self):
        return self.db_conn.execute(text(
            "SELECT * FROM background_tasks WHERE user_id = :user_id AND task = 'lastfm_backfill' ORDER BY id"
        ), {"user_id": self.user["id"]}).all()

    def claim_next_chunk(self):
        task_row = self.db_conn.execute(text("""
            UPDATE background_tasks
               SET claimed_at = now(), attempts = attempts + 1
             WHERE id = (SELECT min(id) FROM background_tasks WHERE task = 'lastfm_backfill')
         RETURNING *
        """)).first()
        self.db_conn.commit()
        return task_row

    def run_chunk(self, task_row):
        """ Run a claimed chunk and remove its row afterwards, as the worker does. """
        backfill_chunk(self.db_conn, task_row)
        self.db_conn.execute(text("DELETE FROM background_tasks WHERE id = :id AND claimed_at = :claimed_at"),
                             {"id": task_row.id, "claimed_at": task_row.claimed_at})
        self.db_conn.commit()

    def run_chunks(self):
        with requests_mock.Mocker() as m:
            m.get(API_URL, json=fake_recent_tracks)
            while task_row := self.claim_next_chunk():
                self.run_chunk(task_row)

    def hand_off(self):
        """ Run the live importer, which imports the newest pages and hands the rest to the backfill. """
        with requests_mock.Mocker() as m:
            m.get(API_URL, json=fake_recent_tracks)
            LastfmImporter().process_all_users()

    def hand_off_and_forget(self):
        """ Hand off, then forget the listens the live importer submitted, to check what a chunk submits. """
        self.hand_off()
        self.submitted.clear()

    def latest_listened_at(self):
        return listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)["latest_listened_at"]

    def test_long_history_is_handed_off_and_backfilled_without_gaps(self):
        with self.app.app_context():
            self.hand_off()

            # the live importer imported the newest 5 pages itself, so recent listens show up right away, and
            # carries on from the newest scrobble it saw; the older history overlaps them by the boundary second
            boundary = HISTORY[999]
            self.assertEqual({listen["listened_at"] for listen in self.submitted}, set(HISTORY[:1000]))
            self.assertEqual(self.latest_listened_at(), HISTORY[0])
            [task_row] = self.backfill_tasks()
            self.assertEqual(task_row.metadata["to"], boundary + 1)
            status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
            self.assertEqual(status["status"]["state"], "Importing")

            self.run_chunks()

            # every scrobble, each copy of the shared second included, was submitted at least once
            self.assertEqual(Counter(HISTORY) - Counter(listen["listened_at"] for listen in self.submitted), Counter())
            status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
            self.assertEqual(status["status"]["state"], "Synced")

    def test_live_import_pins_the_window(self):
        with self.app.app_context():
            # a short gap the live importer imports itself
            listens_importer.update_latest_listened_at(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, HISTORY[300])
            now = HISTORY[0] + 3600
            with requests_mock.Mocker() as m, patch("listenbrainz.listens_importer.lastfm.time.time", return_value=now):
                m.get(API_URL, json=fake_recent_tracks)
                LastfmImporter().process_all_users()
                self.assertTrue(m.request_history)
                self.assertEqual({request.qs["to"][0] for request in m.request_history}, {str(now)})

            self.assertEqual(self.backfill_tasks(), [])
            self.assertEqual({listen["listened_at"] for listen in self.submitted}, set(HISTORY[:300]))

    def test_chunk_stops_once_a_delete_is_queued(self):
        with self.app.app_context():
            self.hand_off_and_forget()
            self.db_conn.execute(text(
                "INSERT INTO background_tasks (user_id, task) VALUES (:user_id, 'delete_listens')"
            ), {"user_id": self.user["id"]})
            self.db_conn.commit()

            with requests_mock.Mocker() as m:
                m.get(API_URL, json=fake_recent_tracks)
                self.run_chunk(self.claim_next_chunk())

            self.assertEqual(self.submitted, [])
            self.assertEqual(self.backfill_tasks(), [])

    def test_cancel_imports_removes_queued_chunks(self):
        with self.app.app_context():
            self.hand_off()
            self.assertEqual(len(self.backfill_tasks()), 1)
            cancel_imports(self.user["id"])
            self.assertEqual(self.backfill_tasks(), [])

    def test_disconnecting_stops_the_backfill(self):
        with self.app.app_context():
            self.hand_off_and_forget()
            db_oauth.delete_token(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, remove_import_log=False)

            # no API response is mocked, a request would fail the test
            with requests_mock.Mocker():
                self.run_chunk(self.claim_next_chunk())
            self.assertEqual(self.submitted, [])
            self.assertEqual(self.backfill_tasks(), [])

    def test_resaving_settings_keeps_the_backfill_going(self):
        with self.app.app_context():
            self.hand_off_and_forget()
            self.resave_settings()

            with requests_mock.Mocker() as m:
                m.get(API_URL, json=fake_recent_tracks)
                self.run_chunk(self.claim_next_chunk())
            # the rest of the history, the boundary second included, still arrives
            self.assertEqual({listen["listened_at"] for listen in self.submitted}, set(HISTORY[999:]))

    def test_switching_account_stops_the_old_backfill(self):
        with self.app.app_context():
            self.hand_off_and_forget()
            self.connect(external_user_id="another_lastfm_user")

            with requests_mock.Mocker():
                self.run_chunk(self.claim_next_chunk())
            self.assertEqual(self.submitted, [])
            self.assertEqual(self.backfill_tasks(), [])

    def assert_requeued(self, failed):
        """ The next successful live poll queues the failed chunk again, with the window it still had. """
        cursor = self.latest_listened_at()
        self.hand_off()
        [task_row] = self.backfill_tasks()
        self.assertEqual(task_row.id, failed.id)
        self.assertIsNone(task_row.failed_at)
        self.assertEqual(task_row.attempts, 0)
        self.assertEqual(task_row.metadata, failed.metadata)
        self.assertEqual(self.latest_listened_at(), cursor)

    def test_paused_user_is_requeued_once_unpaused(self):
        with self.app.app_context():
            self.hand_off_and_forget()
            self.db_conn.execute(text('UPDATE "user" SET is_paused = true WHERE id = :id'), {"id": self.user["id"]})
            self.db_conn.commit()

            with requests_mock.Mocker():
                self.run_chunk(self.claim_next_chunk())
            self.assertEqual(self.submitted, [])
            [failed] = self.backfill_tasks()
            self.assertIsNotNone(failed.failed_at)

            self.db_conn.execute(text('UPDATE "user" SET is_paused = false WHERE id = :id'), {"id": self.user["id"]})
            self.db_conn.commit()
            self.assert_requeued(failed)

    def test_private_profile_keeps_the_window(self):
        with self.app.app_context():
            self.hand_off_and_forget()

            with requests_mock.Mocker() as m:
                m.get(API_URL, status_code=403, json={"error": 17, "message": "Login: User required to be logged in"})
                self.run_chunk(self.claim_next_chunk())
            [failed] = self.backfill_tasks()
            self.assertIsNotNone(failed.failed_at)

            # the user makes their profile public and saves their settings again, which clears the error
            self.resave_settings()
            self.assert_requeued(failed)

    def test_failed_chunk_is_requeued_without_fetching_again(self):
        with self.app.app_context(), patch("listenbrainz.background.listens_importer.lastfm_backfill.CHUNK_PAGES", 1):
            self.hand_off_and_forget()
            with requests_mock.Mocker() as m:
                m.get(API_URL, json=fake_recent_tracks)
                self.run_chunk(self.claim_next_chunk())
            # the next chunk fails for good, as the worker marks it after the last attempt
            self.db_conn.execute(text("UPDATE background_tasks SET failed_at = now(), claimed_at = NULL"))
            self.db_conn.commit()
            [failed] = self.backfill_tasks()

            self.assert_requeued(failed)
            self.run_chunks()

            # every listen arrived, and only the boundary second between the two chunks was fetched twice
            timestamps = [listen["listened_at"] for listen in self.submitted]
            self.assertEqual(set(timestamps), set(HISTORY[999:]))
            self.assertEqual(len(timestamps), len(HISTORY[999:]) + 1)

    def test_released_chunk_does_not_queue_a_second_chain(self):
        with self.app.app_context():
            self.hand_off()
            task_row = self.claim_next_chunk()
            # released while running, e.g. on shutdown: it will run again from its window
            self.db_conn.execute(text("UPDATE background_tasks SET claimed_at = NULL WHERE id = :id"), {"id": task_row.id})
            self.db_conn.commit()

            with requests_mock.Mocker() as m:
                m.get(API_URL, json=fake_recent_tracks)
                backfill_chunk(self.db_conn, task_row)

            [remaining] = self.backfill_tasks()
            self.assertEqual(remaining.id, task_row.id)
