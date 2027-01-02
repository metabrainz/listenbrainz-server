from psycopg2 import DatabaseError
import uuid

from listenbrainz.db.testing import DatabaseTestCase
from listenbrainz.webserver.testing import ServerTestCase

from unittest import mock
from flask import Response
from werkzeug.exceptions import InternalServerError
from listenbrainz.webserver import _add_retry_after_header


class APIErrorTestCase(DatabaseTestCase, ServerTestCase):

    def setUp(self):
        ServerTestCase.setUp(self)
        DatabaseTestCase.setUp(self)
        self.app.config["TESTING"] = False

    @mock.patch('listenbrainz.webserver.views.stats_api.db_user.get_by_mb_id')
    def test_api_error_unexpected_error_returns_json(self, mock_db_get):
        mock_db_get.side_effect = DatabaseError()
        r = self.client.get('/1/stats/user/iliekcomputers/artists')
        self.assert500(r)
        self.assertEqual(r.json['error'], 'An unknown error occured.')

    def test_add_retry_after_header(self):
        response = Response(status=429)
        response.headers["X-RateLimit-Reset-In"] = "12"
        _add_retry_after_header(response)
        self.assertEqual(response.headers["Retry-After"], "12")

    def test_add_retry_after_preserves_existing_header(self):
        response = Response(status=429)
        response.headers["X-RateLimit-Reset-In"] = "12"
        response.headers["Retry-After"] = "20"
        _add_retry_after_header(response)
        self.assertEqual(response.headers["Retry-After"], "20")

    def test_add_retry_after_ignores_non_429_response(self):
        response = Response(status=200)
        response.headers["X-RateLimit-Reset-In"] = "12"
        _add_retry_after_header(response)
        self.assertNotIn("Retry-After", response.headers)

    def test_add_retry_after_does_not_fabricate_delay(self):
        response = Response(status=429)
        _add_retry_after_header(response)
        self.assertNotIn("Retry-After", response.headers)
        self.assertNotIn("Access-Control-Expose-Headers", response.headers)

    def test_add_retry_after_exposes_header_and_preserves_existing_headers(self):
        response = Response(status=429)
        response.headers["X-RateLimit-Reset-In"] = "12"
        response.headers["Access-Control-Expose-Headers"] = (
            "X-RateLimit-Limit, X-RateLimit-Remaining"
        )
        _add_retry_after_header(response)

        exposed_headers = [
            name.strip().lower()
            for name in response.headers["Access-Control-Expose-Headers"].split(",")
        ]
        self.assertIn("retry-after", exposed_headers)
        self.assertIn("x-ratelimit-limit", exposed_headers)
        self.assertIn("x-ratelimit-remaining", exposed_headers)
        self.assertEqual(exposed_headers.count("retry-after"), 1)

    def test_add_retry_after_exposes_existing_retry_after_without_duplicates(self):
        response = Response(status=429)
        response.headers["Retry-After"] = "20"
        response.headers["Access-Control-Expose-Headers"] = (
            " retry-after , X-RateLimit-Reset-In, RETRY-AFTER "
        )
        _add_retry_after_header(response)

        exposed_headers = [
            name.strip().lower()
            for name in response.headers["Access-Control-Expose-Headers"].split(",")
        ]
        self.assertEqual(exposed_headers.count("retry-after"), 1)
        self.assertIn("x-ratelimit-reset-in", exposed_headers)

    def test_validate_token_rate_limit_exercises_after_request_callback(self):
        uuid_value = uuid.uuid4().int
        test_ip = ".".join(str((uuid_value >> shift) & 255) for shift in (24, 16, 8, 0))

        final_response = None
        for _ in range(35):
            final_response = self.client.get(
                "/1/validate-token",
                environ_overrides={
                    "REMOTE_ADDR": test_ip,
                    "HTTP_X_FORWARDED_FOR": test_ip,
                },
            )
            if final_response.status_code == 429:
                break

        self.assertIsNotNone(final_response)
        self.assertEqual(final_response.status_code, 429)
        self.assertIn("Retry-After", final_response.headers)
        self.assertIn("X-RateLimit-Reset-In", final_response.headers)
        self.assertEqual(
            final_response.headers["Retry-After"],
            final_response.headers["X-RateLimit-Reset-In"],
        )

        exposed_headers = [
            name.strip().lower()
            for name in final_response.headers["Access-Control-Expose-Headers"].split(",")
        ]
        self.assertIn("retry-after", exposed_headers)
        self.assertTrue(
            any(name.startswith("x-ratelimit-") for name in exposed_headers),
            exposed_headers,
        )
