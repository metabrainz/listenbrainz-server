from datetime import datetime, timedelta, timezone
from unittest import mock

import requests_mock
from freezegun import freeze_time

import listenbrainz.db.external_service_oauth as db_oauth
import listenbrainz.db.listens_importer as db_import
import listenbrainz.db.user as db_user
from data.model.external_service import ExternalServiceType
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
