import hashlib
import json
import unittest
from unittest.mock import patch

import requests

from listenbrainz.domain.subsonic import SubsonicClient, SubsonicError


def response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result.headers['Content-Type'] = 'application/json'
    result._content = json.dumps(payload).encode()
    return result


class SubsonicClientTest(unittest.TestCase):
    def setUp(self):
        self.auth = {'username': 'private-user', 'md5_auth_token': 'private-token', 'salt': 'private-salt'}
        self.client = SubsonicClient('https://example.test/subsonic/', 'Example', suffix='.view')
        self.get = patch('listenbrainz.domain.subsonic.requests.get').start()
        self.addCleanup(patch.stopall)

    def test_request_preserves_provider_options_and_protects_auth_params(self):
        payload = {'status': 'ok', 'searchResult3': {'song': []}}
        self.get.return_value = response({'subsonic-response': payload})
        self.assertEqual(self.client.request('search3', self.auth, {'query': 'song', 'u': 'other'},
                                             timeout=30, user_id=123), payload)
        self.get.assert_called_once_with('https://example.test/subsonic/rest/search3.view', params={
            'query': 'song', 'u': 'private-user', 't': 'private-token', 's': 'private-salt',
            'v': '1.16.1', 'c': 'listenbrainz', 'f': 'json',
        }, timeout=30)

    def test_invalid_urls_rejected_before_request(self):
        for base in (
            "https://example.test?", "https://example.test#",
            "https://user:password@example.test", "https://example.test:invalid",
            "https://example.test\n", None, 42,
        ):
            with self.subTest(base=base), self.assertRaises(SubsonicError) as caught:
                SubsonicClient(base, "Example").request("ping", self.auth)
            self.assertEqual(caught.exception.stage, "invalid_url")
        self.get.assert_not_called()

    def test_methods_and_suffixes_cannot_change_url_structure(self):
        for method in ("../ping", "//other.example", "ping?x=1", "ping#fragment", None):
            with self.subTest(method=method), self.assertRaises(SubsonicError):
                self.client.request(method, self.auth)
        for suffix in ("?", "#", "/other"):
            with self.subTest(suffix=suffix), self.assertRaises(SubsonicError):
                SubsonicClient("https://example.test", "Example", suffix=suffix)
        self.get.assert_not_called()

    def test_navidrome_style_paths_and_stored_base_revalidation(self):
        client = SubsonicClient("https://example.test/music/", "Example")
        payload = {"status": "ok"}
        self.get.return_value = response({"subsonic-response": payload})
        for method in ("ping", "getStarred"):
            with self.subTest(method=method):
                self.assertEqual(client.request(method, self.auth), payload)
                self.assertEqual(self.get.call_args.args[0], f"https://example.test/music/rest/{method}")
        self.get.reset_mock()
        client.base_url = "https://example.test?"
        with self.assertRaises(SubsonicError):
            client.request("getStarred", self.auth)
        self.get.assert_not_called()

    def test_tokens_preserve_password_whitespace_and_use_fresh_salts(self):
        password = ' password '
        first_token, first_salt = self.client.generate_token(password)
        second_token, second_salt = self.client.generate_token(password)
        self.assertEqual(first_token, hashlib.md5((password + first_salt).encode()).hexdigest())
        self.assertNotEqual(first_salt, second_salt)
        self.assertNotEqual(first_token, second_token)

    def test_protocol_failures_are_structured_and_do_not_expose_upstream_content(self):
        cases = [
            (None, 200, 'missing_subsonic_response', False),
            ({'subsonic-response': []}, 200, 'missing_subsonic_response', False),
            ({'subsonic-response': {'status': 'failed', 'error': {'code': 40, 'message': 'private-token'}}},
             200, 'subsonic_error', True),
            ({'subsonic-response': {'status': 'failed', 'error': {'code': 'private-token'}}},
             200, 'subsonic_error', False),
            ({'subsonic-response': {'status': 'failed', 'error': []}}, 200, 'subsonic_error', False),
            ({'error': 'private-token'}, 401, 'http', True),
            ({'error': 'private-token'}, 403, 'http', True),
            ({'error': 'private-token'}, 500, 'http', False),
        ]
        for payload, status, stage, is_auth in cases:
            with self.subTest(payload=payload, status=status):
                self.get.return_value = response(payload, status)
                with self.assertLogs('listenbrainz.domain.subsonic', level='WARNING') as logs:
                    with self.assertRaises(SubsonicError) as caught:
                        self.client.request('ping', self.auth)
                self.assertEqual(caught.exception.stage, stage)
                self.assertEqual(caught.exception.is_authentication_error, is_auth)
                self.assertEqual(caught.exception.http_status, status)
                self.assertNotIn('private-token', str(caught.exception) + str(logs.output))

    def test_invalid_json_does_not_expose_body(self):
        self.get.return_value = response(None)
        self.get.return_value._content = b'<error>private-token</error>'
        with self.assertLogs('listenbrainz.domain.subsonic', level='WARNING') as logs:
            with self.assertRaises(SubsonicError) as caught:
                self.client.request('ping', self.auth)
        self.assertEqual(caught.exception.stage, 'invalid_json')
        self.assertNotIn('private-token', str(caught.exception) + str(logs.output))

    def test_transport_failures_do_not_expose_credential_urls(self):
        for exception in [requests.Timeout, requests.ConnectionError]:
            with self.subTest(exception=exception):
                self.get.side_effect = exception('https://example.test/?t=private-token')
                with self.assertLogs('listenbrainz.domain.subsonic', level='WARNING') as logs:
                    with self.assertRaises(SubsonicError) as caught:
                        self.client.request('ping', self.auth)
                self.assertEqual(caught.exception.stage, 'request')
                self.assertEqual(caught.exception.timed_out, exception is requests.Timeout)
                self.assertNotIn('private-token', str(caught.exception) + str(logs.output))

