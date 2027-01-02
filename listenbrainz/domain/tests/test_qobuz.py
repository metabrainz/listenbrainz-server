import hashlib
from unittest.mock import patch

import requests_mock

from data.model.external_service import ExternalServiceType
from listenbrainz.db import user as db_user, external_service_oauth as db_oauth
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceInvalidGrantError
from listenbrainz.domain.qobuz import QobuzService
from listenbrainz.tests.integration import IntegrationTestCase

API = "https://www.qobuz.com/api.json/0.2"


def make_track(track_id, title, artist, isrc=None, streamable=True):
    return {
        "id": track_id,
        "title": title,
        "version": None,
        "duration": 245,
        "isrc": isrc,
        "streamable": streamable,
        "performer": {"name": artist},
        "album": {
            "id": "album1",
            "title": "Some Album",
            "artist": {"name": artist},
            "image": {"large": "https://static.qobuz.com/large.jpg"},
        },
    }


class QobuzServiceTestCase(IntegrationTestCase):

    def setUp(self):
        super().setUp()
        self.app.config["QOBUZ_APP_ID"] = "123456789"
        self.app.config["QOBUZ_APP_SECRET"] = "app-secret"
        self.app.config["QOBUZ_STREAM_FORMAT_ID"] = 6
        self.user = db_user.get_or_create(self.db_conn, 21, "qobuz_user")

    @requests_mock.Mocker()
    def test_connect_user(self, mock_requests):
        mock_requests.get(f"{API}/user/login", json={
            "user": {"id": 4242, "credential": {"parameters": {"lossless_streaming": True}}},
            "user_auth_token": "qobuz-token",
        })
        with self.app.app_context():
            QobuzService().connect_user(self.user["id"], "user@example.org", "hunter2")

        request = mock_requests.last_request
        self.assertEqual(request.qs["email"], ["user@example.org"])
        self.assertEqual(request.qs["password"], [hashlib.md5(b"hunter2").hexdigest()])
        self.assertEqual(request.headers["X-App-Id"], "123456789")

        token = db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ)
        self.assertEqual(token["access_token"], "qobuz-token")
        self.assertEqual(token["external_user_id"], "4242")

    @requests_mock.Mocker()
    def test_login_invalid_credentials(self, mock_requests):
        mock_requests.get(f"{API}/user/login", status_code=401,
                          json={"status": "error", "code": 401, "message": "Invalid username/email and password"})
        with self.app.app_context(), self.assertRaises(ExternalServiceInvalidGrantError):
            QobuzService().login("user@example.org", "wrong")

    @requests_mock.Mocker()
    def test_login_free_account(self, mock_requests):
        mock_requests.get(f"{API}/user/login", json={
            "user": {"id": 4242, "credential": {"parameters": None}},
            "user_auth_token": "qobuz-token",
        })
        with self.app.app_context(), self.assertRaises(ExternalServiceError):
            QobuzService().login("user@example.org", "hunter2")

    def test_not_configured(self):
        self.app.config["QOBUZ_APP_ID"] = ""
        with self.app.app_context():
            service = QobuzService()
            self.assertFalse(service.is_configured())
            with self.assertRaises(ExternalServiceError):
                service.login("user@example.org", "hunter2")

    @requests_mock.Mocker()
    def test_search_track_prefers_isrc(self, mock_requests):
        mock_requests.get(f"{API}/track/search", json={"tracks": {"items": [
            make_track(1, "Other", "Someone", isrc="GBAAA0000001"),
            make_track(2, "Song", "Artist", isrc="USABC1234567"),
        ]}})
        with self.app.app_context():
            track = QobuzService().search_track("token", "Song", "Artist", isrc="usabc1234567")
        self.assertEqual(track["id"], 2)
        self.assertEqual(track["artist"], "Artist")
        self.assertEqual(track["image"], "https://static.qobuz.com/large.jpg")
        self.assertEqual(mock_requests.last_request.qs["query"], ["usabc1234567"])
        self.assertEqual(mock_requests.last_request.headers["X-User-Auth-Token"], "token")

    @requests_mock.Mocker()
    def test_search_track_matches_artist_and_skips_unstreamable(self, mock_requests):
        mock_requests.get(f"{API}/track/search", json={"tracks": {"items": [
            make_track(1, "Song", "Artist", streamable=False),
            make_track(2, "Song (Karaoke)", "Cover Band"),
            make_track(3, "Song", "The Artist"),
        ]}})
        with self.app.app_context():
            track = QobuzService().search_track("token", "Song", "Artist")
        self.assertEqual(track["id"], 3)

    @requests_mock.Mocker()
    def test_search_track_no_results(self, mock_requests):
        mock_requests.get(f"{API}/track/search", json={"tracks": {"items": []}})
        with self.app.app_context():
            self.assertIsNone(QobuzService().search_track("token", "Song", "Artist"))

    @requests_mock.Mocker()
    def test_get_stream_url(self, mock_requests):
        mock_requests.get(f"{API}/track/getFileUrl", json={
            "url": "https://streaming.qobuz.example/file.flac",
            "mime_type": "audio/flac",
            "duration": 245,
            "format_id": 6,
        })
        with self.app.app_context(), patch("listenbrainz.domain.qobuz.time.time", return_value=1700000000):
            stream = QobuzService().get_stream_url("token", 1234)

        self.assertEqual(stream["url"], "https://streaming.qobuz.example/file.flac")
        qs = mock_requests.last_request.qs
        expected_sig = hashlib.md5(
            b"trackgetFileUrlformat_id6intentstreamtrack_id12341700000000app-secret"
        ).hexdigest()
        self.assertEqual(qs["request_ts"], ["1700000000"])
        self.assertEqual(qs["request_sig"], [expected_sig])
        self.assertEqual(qs["format_id"], ["6"])

    @requests_mock.Mocker()
    def test_get_stream_url_sample_only(self, mock_requests):
        mock_requests.get(f"{API}/track/getFileUrl", json={
            "url": "https://streaming.qobuz.example/sample.mp3",
            "sample": True,
        })
        with self.app.app_context(), self.assertRaises(ExternalServiceError):
            QobuzService().get_stream_url("token", 1234)

    @requests_mock.Mocker()
    def test_expired_token(self, mock_requests):
        mock_requests.get(f"{API}/track/search", status_code=401, json={"message": "User authentication is required."})
        with self.app.app_context(), self.assertRaises(ExternalServiceInvalidGrantError):
            QobuzService().search_track("token", "Song", "Artist")

    def test_get_authorize_url(self):
        self.app.config["QOBUZ_OAUTH_PRIVATE_KEY"] = "private-key"
        self.app.config["QOBUZ_REDIRECT_URI"] = "https://listenbrainz.org/settings/music-services/qobuz/callback/"
        with self.app.app_context():
            service = QobuzService()
            self.assertTrue(service.is_oauth_configured())
            url = service.get_authorize_url("some-state")
        self.assertEqual(
            url,
            "https://www.qobuz.com/signin/oauth?ext_app_id=123456789&redirect_url="
            "https%3A%2F%2Flistenbrainz.org%2Fsettings%2Fmusic-services%2Fqobuz%2Fcallback%2F%3Fstate%3Dsome-state"
        )

    def test_oauth_not_configured(self):
        self.app.config["QOBUZ_OAUTH_PRIVATE_KEY"] = ""
        with self.app.app_context():
            self.assertFalse(QobuzService().is_oauth_configured())

    @requests_mock.Mocker()
    def test_connect_user_with_code(self, mock_requests):
        self.app.config["QOBUZ_OAUTH_PRIVATE_KEY"] = "private-key"
        mock_requests.get(f"{API}/oauth/callback", json={"token": "oauth-token", "user_id": 4242})
        with self.app.app_context():
            QobuzService().connect_user_with_code(self.user["id"], "the-code")

        qs = mock_requests.last_request.qs
        self.assertEqual(qs["code"], ["the-code"])
        self.assertEqual(qs["private_key"], ["private-key"])
        token = db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ)
        self.assertEqual(token["access_token"], "oauth-token")
        self.assertEqual(token["external_user_id"], "4242")
