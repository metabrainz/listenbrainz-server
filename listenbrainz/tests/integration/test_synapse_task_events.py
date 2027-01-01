import os
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import requests_mock
from freezegun import freeze_time
from sqlalchemy import text

import listenbrainz.db.external_service_oauth as db_oauth
import listenbrainz.db.listens_importer as db_import
import listenbrainz.db.user as db_user
from data.model.external_service import ExternalServiceType
from listenbrainz.background.delete import delete_listens_failed, delete_listens_task
from listenbrainz.background.export import export_failed, export_user
from listenbrainz.background.listens_importer import import_failed
from listenbrainz.background.listens_importer.base import update_import_task
from listenbrainz.background.listens_importer.maloja import MalojaListensImporter
from listenbrainz.db import background, user_data_export
from listenbrainz.domain.external_service import ExternalServiceAPIError, ExternalServiceInvalidGrantError, \
    ExternalServiceError
from listenbrainz.domain.spotify import notify_refresh_token_expiry
from listenbrainz.listens_importer.lastfm import LastfmImporter
from listenbrainz.listens_importer.spotify import SpotifyImporter
from listenbrainz.tests.integration import test_synapse_publish


class SynapseTaskEventsTestCase(test_synapse_publish.SynapsePublishTestBase):

    def setUp(self):
        super().setUp()
        # Importers and background tasks run outside a request, so the tests do too.
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.user = db_user.get_or_create(self.db_conn, 401, "ansh")
        self.recipients = [str(self.user["musicbrainz_row_id"])]
        self.app.config["LASTFM_API_KEY"] = "key"
        self.app.config["LASTFM_API_URL"] = "https://ws.audioscrobbler.com/2.0/"

    def connect(self, service, **kwargs):
        db_oauth.save_token(self.db_conn, user_id=self.user["id"], service=service, access_token="token",
                            refresh_token="refresh", token_expires_ts=None, record_listens=True, scopes=[],
                            external_user_id="ansh", **kwargs)

    def claimed(self, error=None, **fields):
        """Return the user as the importer sees it after claiming it."""
        claimed = dict(self.user, user_id=self.user["id"], status={"count": 0}, error=error, external_user_id="ansh",
                       access_token="token", refresh_token="refresh", latest_listened_at=None, last_updated=None,
                       token_expires=datetime.now(timezone.utc) + timedelta(hours=1))
        return {**claimed, **fields}

    def sync(self, outcome, reason, **extra):
        payload = {
            "subject_id": extra.pop("service", "lastfm"),
            "outcome": outcome,
            "reason": reason,
            "url": f"{self.root}/settings/music-services/details/",
        }
        payload["service"] = {"id": payload["subject_id"],
                              "name": {"lastfm": "Last.fm", "spotify": "Spotify"}[payload["subject_id"]]}
        payload.update(extra)
        return payload

    @freeze_time("2026-12-17 09:00:00")
    def test_spotify_revoked_needs_action_and_keeps_the_stored_reason(self):
        self.connect(ExternalServiceType.SPOTIFY)
        user = self.claimed()
        user["token_expires"] = datetime.now(timezone.utc) - timedelta(minutes=1)
        with mock.patch("listenbrainz.domain.spotify.SpotifyService.refresh_access_token",
                        side_effect=ExternalServiceInvalidGrantError), self.assertRaises(ExternalServiceError):
            SpotifyImporter().process_one_user(user)

        since = int(datetime(2026, 12, 17, 9, tzinfo=timezone.utc).timestamp())
        message = self.published()
        self.assertEqual(message["payload"], self.sync("action_needed", "token_revoked", service="spotify"))
        self.assertEqual(message["recipients"], self.recipients)
        self.assertEqual(message["idempotency_key"],
                         f"listens_sync:401:spotify:{since}:action_needed:token_revoked")
        error = db_import.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.SPOTIFY)["error"]
        self.assertEqual(error["reason"], "invalid_grant")
        self.assertEqual(error["since"], since)

    def test_spotify_api_error_needs_action_because_spotify_is_not_retried(self):
        self.connect(ExternalServiceType.SPOTIFY)
        with mock.patch.object(SpotifyImporter, "make_api_request", side_effect=ExternalServiceAPIError("borked")), \
                self.assertRaises(ExternalServiceError):
            SpotifyImporter().process_one_user(self.claimed())
        self.assertEqual(self.published()["payload"]["outcome"], "action_needed")

    def lastfm_run(self, importer, **response):
        """Run the Last.fm importer once, with Last.fm returning the given response."""
        importer.exclude_error = False
        with requests_mock.Mocker() as m:
            m.get(self.app.config["LASTFM_API_URL"], **response)
            importer.process_all_users()

    def test_lastfm_retried_error_and_its_recovery_are_not_notified(self):
        self.connect(ExternalServiceType.LASTFM)
        importer = LastfmImporter()
        with freeze_time("2026-12-17 09:00:00"):
            self.lastfm_run(importer, status_code=500, text="down")
        with freeze_time("2026-12-17 10:00:00"):
            self.lastfm_run(importer, status_code=500, text="down")
        # The stored since stays at the first error, so the email isn't sent again either.
        stored = db_import.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)["error"]
        self.assertEqual(stored["since"], int(datetime(2026, 12, 17, 9, tzinfo=timezone.utc).timestamp()))

        self.lastfm_run(importer, json={"recenttracks": {"@attr": {"totalPages": "0"}, "track": []}})
        self.assertIsNone(db_import.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)["error"])
        self.producer.publish.assert_not_called()

    def test_lastfm_error_the_user_must_fix_is_notified_after_a_retried_one(self):
        self.connect(ExternalServiceType.LASTFM)
        importer = LastfmImporter()
        with freeze_time("2026-12-17 09:00:00"):
            self.lastfm_run(importer, status_code=500, text="down")
        since = int(datetime(2026, 12, 17, 9, tzinfo=timezone.utc).timestamp())

        self.producer.reset_mock()
        self.lastfm_run(importer, status_code=403, json={"error": 17, "message": "private"})
        message = self.published()
        self.assertEqual(message["payload"], self.sync("action_needed", "private_profile"))
        self.assertEqual(message["idempotency_key"], f"listens_sync:401:lastfm:{since}:action_needed:private_profile")

    def test_lastfm_user_not_found_and_missing_username(self):
        self.connect(ExternalServiceType.LASTFM)
        self.lastfm_run(LastfmImporter(), status_code=404, text="not found")
        self.assertEqual(self.published()["payload"], self.sync("action_needed", "user_not_found"))

        self.producer.reset_mock()
        with self.assertRaises(ExternalServiceError):
            LastfmImporter().process_one_user(self.claimed(external_user_id=None))
        self.assertEqual(self.published()["payload"], self.sync("action_needed", "username_missing"))
        error = db_import.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)["error"]
        self.assertFalse(error["retry"])

    def test_lastfm_rate_limit_keeps_the_stored_error(self):
        self.connect(ExternalServiceType.LASTFM)
        db_import.update_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, "Error", 0,
                                error={"message": "down", "retry": True, "since": 1765962000})
        self.lastfm_run(LastfmImporter(), status_code=429, text="slow down")
        stored = db_import.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)["error"]
        self.assertEqual(stored["since"], 1765962000)
        self.producer.publish.assert_not_called()

    @freeze_time("2026-12-17 09:00:00")
    def test_spotify_reconnect_reminders(self):
        for days, stage in ((20, "1m"), (5, "1w")):
            with self.subTest(stage=stage):
                expires = datetime.now(timezone.utc) + timedelta(days=days)
                self.connect(ExternalServiceType.SPOTIFY, refresh_token_expires=expires)
                self.producer.reset_mock()
                with mock.patch("listenbrainz.domain.spotify.send_mail"):
                    notify_refresh_token_expiry(self.db_conn)
                message = self.published()
                self.assertEqual(message["payload"], self.sync("warning", "token_expiring", service="spotify",
                                                               expires_at=int(expires.timestamp())))
                self.assertEqual(message["idempotency_key"],
                                 f"listens_sync:401:spotify:token_expiring:{stage}:{int(expires.timestamp())}")

    def run_maloja_import(self, path):
        created = background.create_import_task(
            self.db_conn, user_id=self.user["id"], service="maloja", from_date=datetime(1970, 1, 1, tzinfo=timezone.utc),
            to_date=datetime.now(timezone.utc), file_path="upload.json", filename="upload.json")
        self.db_conn.commit()
        import_task = self.db_conn.execute(text("SELECT * FROM user_data_import WHERE id = :id"),
                                           {"id": created["import_id"]}).mappings().first()
        base = "listenbrainz.background.listens_importer.base"
        with mock.patch(f"{base}.download_import_file", return_value=path), mock.patch(f"{base}.delete_import_file"):
            MalojaListensImporter(self.db_conn, self.listens_conn).import_listens(self.user["id"], dict(import_task))
        return created["import_id"]

    def test_file_import_completed_with_counts(self):
        testdata = os.path.join(os.path.dirname(__file__), "..", "..", "testdata")
        import_id = self.run_maloja_import(os.path.join(testdata, "maloja.json"))
        metadata = self.db_conn.execute(text("SELECT metadata FROM user_data_import WHERE id = :id"),
                                        {"id": import_id}).scalar()
        message = self.published()
        self.assertEqual(message["payload"], {
            "subject_id": str(import_id),
            "service": {"id": "maloja", "name": "Maloja"},
            "outcome": "completed",
            "counts": {"imported": metadata["success_count"],
                       "skipped": metadata["attempted_count"] - metadata["success_count"]},
            "url": f"{self.root}/settings/import/",
        })
        self.assertGreater(metadata["success_count"], 0)
        self.assertEqual(message["idempotency_key"], f"listens_import:{import_id}:completed")

    def test_file_import_of_a_broken_file_is_file_invalid(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            f.write("{not json")
            f.flush()
            import_id = self.run_maloja_import(f.name)
        self.assertEqual(self.published()["payload"], {
            "subject_id": str(import_id),
            "service": {"id": "maloja", "name": "Maloja"},
            "outcome": "failed",
            "reason": "file_invalid",
            "url": f"{self.root}/settings/import/",
        })

    def test_file_import_failing_on_our_side_is_an_internal_error(self):
        with mock.patch.object(MalojaListensImporter, "submit_listens", side_effect=ExternalServiceError("db down")):
            testdata = os.path.join(os.path.dirname(__file__), "..", "..", "testdata")
            self.run_maloja_import(os.path.join(testdata, "maloja.json"))
        self.assertEqual(self.published()["payload"]["reason"], "internal_error")

    def test_import_failure_hook_notifies_only_if_the_import_did_not(self):
        def failed_import(status):
            created = background.create_import_task(
                self.db_conn, user_id=self.user["id"], service="maloja",
                from_date=datetime(2021, 1, 1, tzinfo=timezone.utc), to_date=datetime(2022, 1, 1, tzinfo=timezone.utc),
                file_path="xyz.json", filename="xyz.json")
            self.db_conn.commit()
            update_import_task(self.db_conn, created["import_id"], status=status)
            with mock.patch("listenbrainz.background.listens_importer.delete_import_file"):
                import_failed(self.db_conn, SimpleNamespace(user_id=self.user["id"],
                                                            metadata={"import_id": created["import_id"]}))
            return created["import_id"]

        # The worker died during the import, so the user hasn't been notified yet.
        import_id = failed_import("in_progress")
        message = self.published()
        self.assertEqual(message["payload"]["reason"], "internal_error")
        self.assertEqual(message["idempotency_key"], f"listens_import:{import_id}:failed")

        # The import marked itself failed and already notified the user, e.g. for an unsupported service.
        self.producer.reset_mock()
        failed_import("failed")
        self.producer.publish.assert_not_called()

        # The import completed and the user was told, so a later failure of the task is not reported to them.
        import_id = failed_import("completed")
        self.producer.publish.assert_not_called()
        status = self.db_conn.execute(text("SELECT metadata->>'status' FROM user_data_import WHERE id = :id"),
                                      {"id": import_id}).scalar()
        self.assertEqual(status, "completed")

    def test_export_completed(self):
        export_id = user_data_export.request_user_data_export(self.db_conn, self.user["id"])["export_id"]
        export_user(self.db_conn, self.listens_conn, self.user["id"], {"export_id": export_id})
        available_until = self.db_conn.execute(text("SELECT available_until FROM user_data_export WHERE id = :id"),
                                               {"id": export_id}).scalar()
        message = self.published()
        self.assertEqual(message["payload"], {"subject_id": str(export_id), "outcome": "completed",
                                              "expires_at": int(available_until.timestamp()),
                                              "url": f"{self.root}/settings/export/"})
        self.assertEqual(message["idempotency_key"], f"data_export:{export_id}:completed")

        # If the worker dies after the export completed, the export must not be reported as failed.
        self.producer.reset_mock()
        export_failed(self.db_conn, SimpleNamespace(user_id=self.user["id"], metadata={"export_id": export_id}))
        self.producer.publish.assert_not_called()
        self.assertEqual(user_data_export.get_export_task(self.db_conn, self.user["id"], export_id)["status"],
                         "completed")

    def test_export_failed(self):
        export_id = user_data_export.request_user_data_export(self.db_conn, self.user["id"])["export_id"]
        export_failed(self.db_conn, SimpleNamespace(user_id=self.user["id"], metadata={"export_id": export_id}))
        message = self.published()
        self.assertEqual(message["payload"], {"subject_id": str(export_id), "outcome": "failed",
                                              "reason": "internal_error", "url": f"{self.root}/settings/export/"})
        self.assertEqual(message["idempotency_key"], f"data_export:{export_id}:failed")

        # The user deleted the export before its last attempt failed.
        self.producer.reset_mock()
        export_failed(self.db_conn, SimpleNamespace(user_id=self.user["id"], metadata={"export_id": 999999}))
        self.producer.publish.assert_not_called()

    def test_delete_listens(self):
        task = SimpleNamespace(user_id=self.user["id"], id=77310, created=datetime.now(timezone.utc))
        delete_listens_task(self.db_conn, self.listens_conn, task)
        message = self.published()
        self.assertEqual(message["payload"], {"subject_id": "77310", "outcome": "completed"})
        self.assertEqual(message["idempotency_key"], "listens_delete:77310:completed")

        self.producer.reset_mock()
        delete_listens_failed(self.db_conn, task)
        self.assertEqual(self.published()["payload"], {"subject_id": "77310", "outcome": "failed",
                                                       "reason": "internal_error",
                                                       "url": f"{self.root}/settings/delete-listens/"})
