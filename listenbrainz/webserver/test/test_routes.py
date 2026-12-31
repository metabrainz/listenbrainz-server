from unittest import TestCase
from unittest.mock import patch

from werkzeug.exceptions import NotFound

from listenbrainz.db import listens as listens_db
from listenbrainz.webserver import API_PREFIX, create_api_app, create_web_app, listenstore_connection
from listenbrainz.webserver.testing import APICompatServerTestCase, ServerTestCase


def _assert_options_cors_headers(test_case, client, url):
    response = client.options(url)
    test_case.assertEqual(response.status_code, 200)
    headers = set(response.headers.keys())
    test_case.assertIn("Allow", headers)
    test_case.assertIn("Access-Control-Allow-Origin", headers)
    test_case.assertIn("Access-Control-Allow-Methods", headers)
    test_case.assertIn("Access-Control-Max-Age", headers)
    test_case.assertIn("Access-Control-Allow-Headers", headers)


class ProductionRoutesTestCase(TestCase):

    def test_web_app_route_registration(self):
        routes = create_web_app(debug=False).url_map.bind('localhost')

        endpoint, _ = routes.match('/', method='GET')
        self.assertEqual(endpoint, 'index.index_pages')
        with self.assertRaises(NotFound):
            routes.match(f'{API_PREFIX}/submit-listens', method='POST')

    def test_api_app_route_registration(self):
        routes = create_api_app(debug=False).url_map.bind('localhost')

        endpoint, _ = routes.match(f'{API_PREFIX}/submit-listens', method='POST')
        self.assertEqual(endpoint, 'api_v1.submit_listen')
        with self.assertRaises(NotFound):
            routes.match('/', method='GET')


class RoutesTestCase(ServerTestCase):

    def test_routes_have_trailing_slash(self):
        """Check that all user-facing routes have a trailing /"""

        # We don't check some rules.
        # Don't add a / to API endpoints, because a redirect on a POST from an external client
        #  may result in unexpected results
        # Admin endpoints are maintained by flask-admin
        ignored_prefixes = (API_PREFIX, '/admin', '/static', '/syndication-feed')
        # Specific endpoint for deleting accounts from musicbrainz-server (MBS-9680)
        ignored_endpoints = {'index.mb_user_deleter'}

        for rule in self.app.url_map.iter_rules():
            if not rule.rule.startswith(ignored_prefixes) and rule.endpoint not in ignored_endpoints:
                if not rule.rule.endswith('/'):
                    self.fail(f"Rule doesn't end with a trailing slash: {rule.rule} ({rule.endpoint})")


    def test_api_routes_have_options(self):
        """ Ensure that all API routes (which are cors-enabled) also add CORS headers to their options response.
        The flask default doesn't.
        """
        CORS_DISABLED_ENDPOINTS = set()
        for rule in self.app.url_map.iter_rules():
            if rule.rule.startswith((API_PREFIX, "/syndication-feed")) and rule.endpoint not in CORS_DISABLED_ENDPOINTS:
                with self.subTest(rule=rule):
                    url = rule.rule
                    # replace path args requiring an integer with arbitrary integer, and uuid with arbitrary uuid to ensure path matches
                    for arg in rule.arguments:
                        url = url.replace(f"<int:{arg}>", "1")
                        url = url.replace(f"<uuid:{arg}>", "123e4567-e89b-12d3-a456-426614174000")
                    _assert_options_cors_headers(self, self.client, url)

    def test_import_listens_options_when_listenstore_offline(self):
        """Ensure @crossdomain handles OPTIONS before @web_listenstore_needed redirects."""
        with patch.object(listenstore_connection, "store", None), patch.object(listens_db, "engine", None):
            for url in (
                f"{API_PREFIX}/import-listens/",
                f"{API_PREFIX}/import-listens/1/",
                f"{API_PREFIX}/import-listens/list/",
                f"{API_PREFIX}/import-listens/cancel/1/",
            ):
                with self.subTest(url=url):
                    _assert_options_cors_headers(self, self.client, url)


class APICompatRoutesTestCase(APICompatServerTestCase):

    def test_api_compat_routes_have_options(self):
        """Ensure AudioScrobbler compat API endpoints return CORS headers on OPTIONS."""
        for url in ("/2.0/", "/", "/np_1.2", "/protocol_1.2"):
            with self.subTest(url=url):
                _assert_options_cors_headers(self, self.client, url)
