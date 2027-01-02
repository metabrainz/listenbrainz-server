import requests_mock

import listenbrainz.db.user as db_user
from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth as db_oauth
from listenbrainz.tests.integration import IntegrationTestCase

API = "https://www.qobuz.com/api.json/0.2"


class QobuzViewsTestCase(IntegrationTestCase):

    def setUp(self):
        super().setUp()
        self.app.config["QOBUZ_APP_ID"] = "123456789"
        self.app.config["QOBUZ_APP_SECRET"] = "app-secret"
        self.user = db_user.get_or_create(self.db_conn, 1, "qobuz_listener")
        db_user.agree_to_gdpr(self.db_conn, self.user["musicbrainz_id"])
        self.auth_header = {"Authorization": f"Token {self.user['auth_token']}"}

    def _connect(self):
        db_oauth.save_token(
            self.db_conn, user_id=self.user["id"], service=ExternalServiceType.QOBUZ,
            access_token="qobuz-token", refresh_token=None, token_expires_ts=None,
            record_listens=False, scopes=[], external_user_id="4242"
        )

    @requests_mock.Mocker()
    def test_connect_and_disconnect(self, mock_requests):
        mock_requests.get(f"{API}/user/login", json={
            "user": {"id": 4242, "credential": {"parameters": {"lossless_streaming": True}}},
            "user_auth_token": "qobuz-token",
        })
        self.temporary_login(self.user["login_id"])
        response = self.client.post(
            self.custom_url_for("settings.music_services_connect", service_name="qobuz"),
            json={"email": "user@example.org", "password": "hunter2"}
        )
        self.assert200(response)
        token = db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ)
        self.assertEqual(token["access_token"], "qobuz-token")

        response = self.client.post(self.custom_url_for("settings.music_services_details"))
        self.assert200(response)
        self.assertEqual(response.json["current_qobuz_permissions"], "listen")
        self.assertTrue(response.json["qobuz_available"])

        response = self.client.post(
            self.custom_url_for("settings.music_services_disconnect", service_name="qobuz"),
            json={"action": "disable"}
        )
        self.assert200(response)
        self.assertIsNone(db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ))

    @requests_mock.Mocker()
    def test_connect_invalid_credentials(self, mock_requests):
        mock_requests.get(f"{API}/user/login", status_code=401, json={"message": "Invalid credentials"})
        self.temporary_login(self.user["login_id"])
        response = self.client.post(
            self.custom_url_for("settings.music_services_connect", service_name="qobuz"),
            json={"email": "user@example.org", "password": "wrong"}
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid Qobuz email or password.")
        self.assertIsNone(db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ))

    def test_connect_missing_params(self):
        self.temporary_login(self.user["login_id"])
        response = self.client.post(
            self.custom_url_for("settings.music_services_connect", service_name="qobuz"),
            json={"email": "user@example.org"}
        )
        self.assert400(response)

    def test_search_requires_connection(self):
        response = self.client.get("/1/qobuz/search", query_string={"track": "Song"}, headers=self.auth_header)
        self.assert401(response)

    def test_search_requires_auth(self):
        response = self.client.get("/1/qobuz/search", query_string={"track": "Song"})
        self.assert401(response)

    @requests_mock.Mocker()
    def test_search(self, mock_requests):
        self._connect()
        mock_requests.get(f"{API}/track/search", json={"tracks": {"items": [{
            "id": 99, "title": "Song", "streamable": True, "duration": 200,
            "performer": {"name": "Artist"}, "album": {"id": "a1", "title": "Album", "image": {}},
        }]}})
        response = self.client.get("/1/qobuz/search", query_string={"track": "Song", "artist": "Artist"},
                                   headers=self.auth_header)
        self.assert200(response)
        self.assertEqual(response.json["track"]["id"], 99)
        self.assertEqual(mock_requests.last_request.headers["X-User-Auth-Token"], "qobuz-token")

    @requests_mock.Mocker()
    def test_stream(self, mock_requests):
        self._connect()
        mock_requests.get(f"{API}/track/getFileUrl", json={
            "url": "https://streaming.qobuz.example/file.flac", "mime_type": "audio/flac", "duration": 200,
        })
        response = self.client.get("/1/qobuz/track/99/stream", headers=self.auth_header)
        self.assert200(response)
        self.assertEqual(response.json["url"], "https://streaming.qobuz.example/file.flac")

    @requests_mock.Mocker()
    def test_stream_expired_qobuz_token(self, mock_requests):
        self._connect()
        mock_requests.get(f"{API}/track/getFileUrl", status_code=401, json={"message": "Invalid token"})
        response = self.client.get("/1/qobuz/track/99/stream", headers=self.auth_header)
        self.assert401(response)

    def _enable_oauth(self):
        self.app.config["QOBUZ_OAUTH_PRIVATE_KEY"] = "private-key"
        self.app.config["QOBUZ_REDIRECT_URI"] = "http://localhost/settings/music-services/qobuz/callback/"

    def _start_oauth(self):
        self.temporary_login(self.user["login_id"])
        response = self.client.post(
            self.custom_url_for("settings.music_services_disconnect", service_name="qobuz"),
            json={"action": "listen"}
        )
        self.assert200(response)
        url = response.json["url"]
        self.assertTrue(url.startswith("https://www.qobuz.com/signin/oauth?ext_app_id=123456789"))
        with self.client.session_transaction() as session:
            return session["qobuz_oauth_state"]

    def test_oauth_start_not_configured(self):
        self.temporary_login(self.user["login_id"])
        response = self.client.post(
            self.custom_url_for("settings.music_services_disconnect", service_name="qobuz"),
            json={"action": "listen"}
        )
        self.assert400(response)

    @requests_mock.Mocker()
    def test_oauth_flow(self, mock_requests):
        self._enable_oauth()
        mock_requests.get(f"{API}/oauth/callback", json={"token": "oauth-token", "user_id": 4242})
        state = self._start_oauth()

        response = self.client.get(
            self.custom_url_for("settings.music_services_qobuz_callback"),
            query_string={"state": state, "code_autorisation": "the-code"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("qobuz_success", response.location)
        token = db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ)
        self.assertEqual(token["access_token"], "oauth-token")

    @requests_mock.Mocker()
    def test_oauth_callback_invalid_state(self, mock_requests):
        self._enable_oauth()
        self._start_oauth()
        response = self.client.get(
            self.custom_url_for("settings.music_services_qobuz_callback"),
            query_string={"state": "wrong", "code_autorisation": "the-code"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("qobuz_error", response.location)
        self.assertFalse(mock_requests.called)
        self.assertIsNone(db_oauth.get_token(self.db_conn, self.user["id"], ExternalServiceType.QOBUZ))

    def test_global_props_do_not_expose_token(self):
        self._connect()
        self.temporary_login(self.user["login_id"])
        response = self.client.get(self.custom_url_for("settings.index", path=""))
        self.assert200(response)
        body = response.data.decode("utf-8")
        self.assertNotIn("qobuz-token", body)
        self.assertIn('"qobuz":{"connected":true}', body)
