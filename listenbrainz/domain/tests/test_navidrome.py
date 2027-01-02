import hashlib
from unittest.mock import patch

import requests_mock

from listenbrainz.db import user as db_user
from listenbrainz.db import navidrome as db_navidrome
from listenbrainz.domain.navidrome import NavidromeService
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError
from listenbrainz.tests.integration import IntegrationTestCase
from listenbrainz.webserver import create_app


class NavidromeServiceTestCase(IntegrationTestCase):

    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.app.config["NAVIDROME_ENCRYPTION_KEY"] = "cpoJ8jX49UZD7XhUxF9d8wV4_CkyCcHpIlzG-PawZds="
        self.user = db_user.get_or_create(self.db_conn, 12354, "navidrome_user")

    @requests_mock.Mocker()
    def test_authenticate_success(self, mock_requests):
        """Test successful authentication to Navidrome server"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/ping",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "navidrome",
                    "serverVersion": "0.49.3"
                }
            }
        )
        password = "testpassword"
        with self.app.app_context():
            service = NavidromeService()
            encrypted = service.authenticate(
                "https://demo.navidrome.org", "testuser", password
            )
            self.assertEqual(service._decrypt_password(encrypted), password)

    @requests_mock.Mocker()
    def test_authenticate_invalid_credentials(self, mock_requests):
        """Test authentication with invalid credentials"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/ping",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "failed",
                    "error": {
                        "code": 40,
                        "message": "Wrong username or password"
                    }
                }
            }
        )

        with self.app.app_context():
            service = NavidromeService()
            with self.assertRaises(ExternalServiceError) as context:
                service.authenticate(
                    "https://demo.navidrome.org",
                    "testuser",
                    "wrongpassword"
                )
            self.assertIn("Wrong username or password", str(context.exception))

    @requests_mock.Mocker()
    def test_connect_user_success(self, mock_requests):
        """Test successful user connection"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/ping",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "navidrome",
                    "serverVersion": "0.49.3"
                }
            }
        )

        with self.app.app_context():
            service = NavidromeService()
            token_id = service.connect_user(
                user_id=self.user["id"],
                host_url="https://demo.navidrome.org",
                username="testuser",
                password="testpassword"
            )
            result = db_navidrome.get_user_token(self.db_conn, user_id=self.user["id"])
            self.assertEqual(token_id, result["id"])
            self.assertEqual(result["host_url"], "https://demo.navidrome.org")
            self.assertEqual(result["username"], "testuser")
            self.assertEqual(
                service._decrypt_password(result["encrypted_password"]),
                "testpassword"
            )

    @patch.object(NavidromeService, "authenticate")
    def test_connect_user_auth_failure(self, mock_navidrome):
        """Test user connection with authentication failure"""
        mock_navidrome.side_effect = ExternalServiceAPIError("Wrong username or password")
        with self.app.app_context():
            service = NavidromeService()
            with self.assertRaises(ExternalServiceAPIError) as context:
                service.connect_user(
                    user_id=self.user["id"],
                    host_url="https://demo.navidrome.org",
                    username="testuser",
                    password="wrongpassword"
                )
            self.assertIn("Wrong username or password", str(context.exception))

    @requests_mock.Mocker()
    def test_get_and_delete_user(self, mock_requests):
        """Test retrieving user token for Navidrome"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/ping",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "navidrome",
                    "serverVersion": "0.49.3"
                }
            }
        )
        with self.app.app_context():
            service = NavidromeService()
            self.assertIsNone(service.get_user(self.user["id"]))

            password = "testpassword"
            service.connect_user(
                self.user["id"],
                "https://demo.navidrome.org",
                "testuser",
                password
            )
            result = service.get_user(self.user["id"])
            self.assertIsNotNone(result)

            self.assertEqual(result["instance_url"], "https://demo.navidrome.org")
            self.assertEqual(result["username"], "testuser")
            self.assertIsNotNone(result["md5_auth_token"])
            self.assertIsNotNone(result["salt"])
            self.assertIsNone(result["api_key"])
            self.assertEqual(result["auth_method"], "password")

            self.assertEqual(
                result["md5_auth_token"],
                hashlib.md5((password + result["salt"]).encode("utf-8")).hexdigest()
            )

            result = service.get_user(self.user["id"], include_token=False)
            self.assertEqual(result["instance_url"], "https://demo.navidrome.org")
            self.assertEqual(result["username"], "testuser")
            self.assertIsNone(result["md5_auth_token"])
            self.assertIsNone(result["salt"])

            service.remove_user(self.user["id"])
            self.assertIsNone(service.get_user(self.user["id"]))

    @requests_mock.Mocker()
    def test_url_normalization_trailing_slash(self, mock_requests):
        """Test that URLs with trailing slashes are properly normalized"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/ping",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "navidrome",
                    "serverVersion": "0.49.3"
                }
            }
        )
        with self.app.app_context():
            service = NavidromeService()
            
            service.connect_user(
                self.user["id"],
                "https://demo.navidrome.org/",  # Note the trailing slash
                "testuser",
                "testpassword"
            )
            
            result = service.get_user(self.user["id"])
            self.assertIsNotNone(result)
            self.assertEqual(result["instance_url"], "https://demo.navidrome.org")  # No trailing slash
            
            db_result = db_navidrome.get_user_token(self.db_conn, user_id=self.user["id"])
            self.assertEqual(db_result["host_url"], "https://demo.navidrome.org")  # No trailing slash

    @requests_mock.Mocker()
    def test_authenticate_api_key_success(self, mock_requests):
        """Test that a valid API key is accepted and the username is read from tokenInfo"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/tokenInfo",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "type": "navidrome",
                    "serverVersion": "0.65.0",
                    "openSubsonic": True,
                    "tokenInfo": {"username": "apikeyuser"}
                }
            }
        )
        with self.app.app_context():
            service = NavidromeService()
            encrypted, username = service.authenticate_api_key("https://demo.navidrome.org", "my-api-key")
            self.assertEqual(username, "apikeyuser")
            self.assertEqual(service._decrypt_password(encrypted), "my-api-key")

        query = mock_requests.last_request.qs
        self.assertEqual(query["apikey"], ["my-api-key"])
        # OpenSubsonic rejects requests that mix apiKey with other auth params
        for param in ["u", "t", "s", "p"]:
            self.assertNotIn(param, query)

    @requests_mock.Mocker()
    def test_authenticate_api_key_invalid(self, mock_requests):
        """Test that an invalid API key gives the server's error message"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/tokenInfo",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 44, "message": "Invalid API key"}
                }
            }
        )
        with self.app.app_context():
            service = NavidromeService()
            with self.assertRaises(ExternalServiceError) as context:
                service.authenticate_api_key("https://demo.navidrome.org", "bad-key")
            self.assertIn("Invalid API key", str(context.exception))

    @requests_mock.Mocker()
    def test_authenticate_api_key_unsupported_server(self, mock_requests):
        """Test that an older server without tokenInfo gives a clear error"""
        mock_requests.get("https://demo.navidrome.org/rest/tokenInfo", status_code=404)
        with self.app.app_context():
            service = NavidromeService()
            with self.assertRaises(ExternalServiceError) as context:
                service.authenticate_api_key("https://demo.navidrome.org", "my-api-key")
            self.assertIn("0.65.0", str(context.exception))

    @requests_mock.Mocker()
    def test_connect_and_get_user_with_api_key(self, mock_requests):
        """Test connecting with an API key, then getting the auth params"""
        mock_requests.get(
            "https://demo.navidrome.org/rest/tokenInfo",
            status_code=200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "version": "1.16.1",
                    "tokenInfo": {"username": "apikeyuser"}
                }
            }
        )
        with self.app.app_context():
            service = NavidromeService()
            service.connect_user(self.user["id"], "https://demo.navidrome.org/", api_key="my-api-key")

            db_result = db_navidrome.get_user_token(self.db_conn, user_id=self.user["id"])
            self.assertEqual(db_result["username"], "apikeyuser")
            self.assertIsNone(db_result["encrypted_password"])
            self.assertEqual(service._decrypt_password(db_result["encrypted_api_key"]), "my-api-key")

            result = service.get_user(self.user["id"])
            self.assertEqual(result["instance_url"], "https://demo.navidrome.org")
            self.assertEqual(result["username"], "apikeyuser")
            self.assertEqual(result["api_key"], "my-api-key")
            self.assertEqual(result["auth_method"], "api_key")
            self.assertIsNone(result["md5_auth_token"])
            self.assertIsNone(result["salt"])
            self.assertEqual(NavidromeService.get_subsonic_auth_query_params(result), {"apiKey": "my-api-key"})

            result = service.get_user(self.user["id"], include_token=False)
            self.assertIsNone(result["api_key"])
            self.assertEqual(result["auth_method"], "api_key")

    def test_connect_user_without_credentials(self):
        """Test that connecting needs either an API key or a username and password"""
        with self.app.app_context():
            service = NavidromeService()
            with self.assertRaises(ExternalServiceError):
                service.connect_user(self.user["id"], "https://demo.navidrome.org", username="testuser")

    def test_get_subsonic_auth_query_params_password(self):
        """Test that password users get u/t/s parameters"""
        params = NavidromeService.get_subsonic_auth_query_params({
            "username": "testuser",
            "md5_auth_token": "token",
            "salt": "salt",
            "api_key": None,
        })
        self.assertEqual(params, {"u": "testuser", "t": "token", "s": "salt"})
