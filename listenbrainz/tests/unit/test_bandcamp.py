import hashlib
import json
import unittest
from unittest.mock import patch

import requests

from data.model.external_service import ExternalServiceType
from listenbrainz.domain.bandcamp import BandcampService, BANDCAMP_SUBSONIC_URL
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, ExternalServiceInvalidGrantError
from listenbrainz.webserver.views.views_utils import get_current_bandcamp_user


class BandcampServiceTest(unittest.TestCase):
    @staticmethod
    def response(payload, status=200):
        response = requests.Response()
        response.status_code = status
        response.headers['Content-Type'] = 'application/json'
        response._content = json.dumps(payload).encode()
        return response

    @patch('listenbrainz.domain.bandcamp.external_service_oauth.save_token')
    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_connection_stores_derived_credentials_without_importing(self, get, save):
        get.return_value = self.response({'subsonic-response': {'status': 'ok', 'albumList2': {}}})
        auth = BandcampService().connect_user(123, 'fan', 'subsonic-password')
        self.assertEqual(auth['md5_auth_token'], hashlib.md5(('subsonic-password' + auth['salt']).encode()).hexdigest())
        self.assertEqual(get.call_args.args[0], BANDCAMP_SUBSONIC_URL + '/rest/getAlbumList2.view')
        self.assertEqual(get.call_args.kwargs['params']['size'], 1)
        saved = save.call_args.kwargs
        self.assertEqual(saved['service'], ExternalServiceType.BANDCAMP)
        self.assertFalse(saved['record_listens'])
        self.assertEqual(json.loads(saved['access_token']), auth)
        self.assertNotIn('subsonic-password', str(saved))
        self.assertEqual(get_current_bandcamp_user({'oauth_tokens': {'bandcamp': saved}}), auth)

    @patch('listenbrainz.domain.bandcamp.external_service_oauth.save_token')
    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_failed_auth_does_not_replace_existing_connection(self, get, save):
        for result in [
            {'status': 'failed', 'error': {'code': 40}},
            {'status': 'ok'},  # ping-like success without collection data
        ]:
            with self.subTest(result=result):
                get.return_value = self.response({'subsonic-response': result})
                with self.assertRaises(ExternalServiceError):
                    BandcampService().connect_user(123, 'fan', 'bad-password')
                save.assert_not_called()

    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_network_errors_do_not_expose_credentials(self, get):
        get.side_effect = requests.RequestException('request failed: ?t=secret&s=salt')
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaises(ExternalServiceAPIError) as error:
                BandcampService().connect_user(123, 'fan', 'password')
        self.assertIn('stage=request', logs.output[0])
        self.assertIn('exception_type=RequestException', logs.output[0])
        for secret in ['secret', 'salt', 'password']:
            self.assertNotIn(secret, str(error.exception))
            self.assertNotIn(secret, str(logs.output))

    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_upstream_http_failure_is_identifiable_without_logging_body(self, get):
        get.return_value = self.response({'error': 'secret-credential'}, status=500)
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaisesRegex(ExternalServiceAPIError, 'invalid Subsonic credentials or a Bandcamp service error'):
                BandcampService().connect_user(123, 'fan', 'password')
        self.assertIn('stage=http', logs.output[0])
        self.assertIn('http_status=500', logs.output[0])
        self.assertIn('response_format=json', logs.output[0])
        self.assertNotIn('secret-credential', str(logs.output))

    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_invalid_json_and_response_shape_have_distinct_logs(self, get):
        for payload, stage in [(None, 'missing_subsonic_response'),
                               ({'subsonic-response': {'status': 'ok'}}, 'missing_album_list')]:
            with self.subTest(stage=stage):
                get.return_value = self.response(payload)
                with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
                    with self.assertRaises(ExternalServiceAPIError):
                        BandcampService().connect_user(123, 'fan', 'password')
                self.assertIn('stage=' + stage, logs.output[0])
        get.return_value = self.response(None)
        get.return_value._content = b'<error>secret-credential</error>'
        get.return_value.headers['Content-Type'] = 'application/xml'
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaisesRegex(ExternalServiceAPIError, 'invalid JSON'):
                BandcampService().connect_user(123, 'fan', 'password')
        self.assertIn('stage=invalid_json', logs.output[0])
        self.assertIn('response_format=xml', logs.output[0])
        self.assertNotIn('secret-credential', str(logs.output))

    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_subsonic_error_code_is_logged_without_error_message(self, get):
        get.return_value = self.response({'subsonic-response': {
            'status': 'failed', 'error': {'code': 40, 'message': 'secret-credential'},
        }})
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaisesRegex(ExternalServiceError, 'rejected your Subsonic credentials'):
                BandcampService().connect_user(123, 'fan', 'password')
        self.assertIn('subsonic_error_code=40', logs.output[0])
        self.assertNotIn('secret-credential', str(logs.output))

    @patch('listenbrainz.domain.bandcamp.external_service_oauth.save_token')
    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_pasted_credentials_are_trimmed_before_hashing(self, get, save):
        get.return_value = self.response({'subsonic-response': {'status': 'ok', 'albumList2': {}}})
        auth = BandcampService().connect_user(123, '  fan\n', ' secret-password \n')
        self.assertEqual(auth['username'], 'fan')
        self.assertEqual(auth['md5_auth_token'], hashlib.md5(('secret-password' + auth['salt']).encode()).hexdigest())
        self.assertEqual(get.call_args.kwargs['params']['u'], 'fan')
        self.assertEqual(get.call_args.kwargs['params']['t'], auth['md5_auth_token'])
        self.assertEqual(json.loads(save.call_args.kwargs['access_token']), auth)

    @patch('listenbrainz.domain.bandcamp.requests.get')
    def test_whitespace_only_credentials_are_rejected_without_request(self, get):
        for username, password in [('fan', ' \n'), (' \n', 'secret')]:
            with self.subTest(username=username):
                with self.assertRaises(ExternalServiceError):
                    BandcampService().connect_user(123, username, password)
        get.assert_not_called()

    @patch('listenbrainz.domain.bandcamp.external_service_oauth.delete_token')
    def test_disconnect(self, delete):
        BandcampService().remove_user(123)
        self.assertEqual(delete.call_args.args[1:], (123, ExternalServiceType.BANDCAMP))
        self.assertTrue(delete.call_args.kwargs['remove_import_log'])

    def test_anonymous_and_unconnected_global_props(self):
        self.assertEqual(get_current_bandcamp_user(None), {})
        self.assertEqual(get_current_bandcamp_user({'oauth_tokens': {}}), {})


class BandcampSearchTest(unittest.TestCase):
    def setUp(self):
        self.auth = {'username': 'stored-fan', 'md5_auth_token': 'stored-token', 'salt': 'stored-salt'}
        self.get_user = patch.object(BandcampService, 'get_user', return_value=self.auth).start()
        self.get = patch('listenbrainz.domain.bandcamp.requests.get').start()
        self.addCleanup(patch.stopall)

    def test_search_is_bounded_and_uses_stored_credentials(self):
        self.get.return_value = BandcampServiceTest.response({'subsonic-response': {
            'status': 'ok', 'searchResult3': {'song': [{'id': '1', 'title': 'Track', 'artist': 'Artist', 'extra': 'private'}]},
        }})
        songs = BandcampService().search(123, 'Track Artist')
        self.assertEqual(songs, [{'id': '1', 'title': 'Track', 'artist': 'Artist'}])
        self.get_user.assert_called_once_with(123)
        self.assertEqual(self.get.call_args.args[0], BANDCAMP_SUBSONIC_URL + '/rest/search3.view')
        params = self.get.call_args.kwargs['params']
        self.assertEqual((params['u'], params['t'], params['s']), ('stored-fan', 'stored-token', 'stored-salt'))
        for name in ['artistCount', 'artistOffset', 'albumCount', 'albumOffset', 'songOffset']:
            self.assertEqual(params[name], 0)
        self.assertEqual(params['songCount'], 50)
        self.assertEqual(params['query'], 'Track Artist')
        self.assertEqual(self.get.call_args.kwargs['timeout'], 10)

    def test_empty_collection_and_invalid_response_are_distinct(self):
        self.get.return_value = BandcampServiceTest.response({'subsonic-response': {'status': 'ok', 'searchResult3': {}}})
        self.assertEqual(BandcampService().search(123, 'Track'), [])
        self.get.return_value = BandcampServiceTest.response({'subsonic-response': {'status': 'ok'}})
        with self.assertRaises(ExternalServiceAPIError):
            BandcampService().search(123, 'Track')

    def test_missing_or_revoked_connection(self):
        self.get_user.return_value = {}
        with self.assertRaises(ExternalServiceInvalidGrantError):
            BandcampService().search(123, 'Track')
        self.get.assert_not_called()
        self.get_user.return_value = self.auth
        self.get.return_value = BandcampServiceTest.response({'subsonic-response': {
            'status': 'failed', 'error': {'code': 40, 'message': 'stored-token'},
        }})
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaises(ExternalServiceInvalidGrantError):
                BandcampService().search(123, 'Track')
        self.assertNotIn('stored-token', str(logs.output))

    def test_transport_error_does_not_expose_credentials(self):
        self.get.side_effect = requests.RequestException('request failed ?t=stored-token')
        with self.assertLogs('listenbrainz.domain.bandcamp', level='WARNING') as logs:
            with self.assertRaises(ExternalServiceAPIError) as error:
                BandcampService().search(123, 'Track')
        self.assertNotIn('stored-token', str(error.exception))
        self.assertNotIn('stored-token', str(logs.output))


class BandcampConnectionViewsTest(unittest.TestCase):
    def setUp(self):
        from flask import Flask, jsonify
        from flask_login import LoginManager, UserMixin
        from listenbrainz.webserver.errors import APIError
        from listenbrainz.webserver.views.settings import settings_bp

        self.app = Flask(__name__)
        self.app.secret_key = 'test-secret'
        self.app.register_blueprint(settings_bp)
        self.app.register_error_handler(APIError, lambda error: (jsonify(error.to_dict()), error.status_code))
        login = LoginManager(self.app)
        user = UserMixin()
        user.id = 123
        login.user_loader(lambda user_id: user)
        self.client = self.app.test_client()
        self.email_check = patch('listenbrainz.webserver.views.settings._require_current_user_verified_email').start()
        self.service = patch('listenbrainz.webserver.views.settings.BandcampService').start().return_value
        self.service.connect_user.return_value = {'username': 'fan', 'md5_auth_token': 'token', 'salt': 'salt'}
        self.addCleanup(patch.stopall)

    def login(self):
        with self.client.session_transaction() as session:
            session['_user_id'] = '123'
            session['_fresh'] = True

    def test_requires_login(self):
        for action in ['connect', 'disconnect', 'search']:
            response = self.client.post(f'/music-services/bandcamp/{action}/', json={})
            self.assertEqual(response.status_code, 401)
        self.service.connect_user.assert_not_called()
        self.service.remove_user.assert_not_called()

    def test_connects_only_current_user(self):
        self.login()
        response = self.client.post('/music-services/bandcamp/connect/', json={
            'username': ' fan ', 'password': 'secret', 'user_id': 999,
        })
        self.assertEqual(response.status_code, 200)
        self.service.connect_user.assert_called_once_with(123, 'fan', 'secret')
        self.email_check.assert_called_once()
        self.assertEqual(response.json['md5_auth_token'], 'token')

    def test_rejects_malformed_credentials(self):
        self.login()
        for payload in [{}, {'username': 'fan', 'password': 123}, ['fan', 'password'], {'username': ' ', 'password': 'secret'}]:
            with self.subTest(payload=payload):
                response = self.client.post('/music-services/bandcamp/connect/', json=payload)
                self.assertEqual(response.status_code, 400)
        self.service.connect_user.assert_not_called()

    def test_disconnect_does_not_require_verified_email(self):
        self.login()
        response = self.client.post('/music-services/bandcamp/disconnect/', json={})
        self.assertEqual(response.status_code, 200)
        self.service.remove_user.assert_called_once_with(123)
        self.email_check.assert_not_called()

    def test_upstream_failures_are_503_instead_of_bad_credentials(self):
        self.login()
        self.service.connect_user.side_effect = ExternalServiceAPIError('Bandcamp returned HTTP 500')
        response = self.client.post('/music-services/bandcamp/connect/', json={'username': 'fan', 'password': 'secret'})
        self.assertEqual(response.status_code, 503)
        self.assertIn('HTTP 500', response.json['error'])

    def test_invalid_json_is_logged_without_the_request_body(self):
        self.login()
        with self.assertLogs(self.app.logger, level='WARNING') as logs:
            response = self.client.post('/music-services/bandcamp/connect/',
                                        data='{"password": "secret-credential"', content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('stage=invalid_request_json', logs.output[0])
        self.assertNotIn('secret-credential', str(logs.output))

    def test_search_uses_current_user_and_ignores_client_credentials(self):
        self.login()
        self.service.search.return_value = [{'id': '1', 'title': 'Track', 'artist': 'Artist'}]
        response = self.client.post('/music-services/bandcamp/search/', json={
            'query': ' Track Artist ', 'user_id': 999, 'username': 'other', 'url': 'https://other.invalid/',
        })
        self.assertEqual(response.status_code, 200)
        self.service.search.assert_called_once_with(123, 'Track Artist')
        self.assertEqual(response.json['songs'], self.service.search.return_value)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_search_rejects_missing_or_oversized_queries(self):
        self.login()
        for payload in [{}, {'query': ' '}, {'query': 'x' * 513}, {'query': 12}, ['Track']]:
            with self.subTest(payload=payload):
                response = self.client.post('/music-services/bandcamp/search/', json=payload)
                self.assertEqual(response.status_code, 400)
        self.service.search.assert_not_called()

    def test_search_preserves_auth_and_upstream_error_status(self):
        self.login()
        for error, status in [(ExternalServiceInvalidGrantError('Reconnect'), 401),
                              (ExternalServiceAPIError('Bandcamp unavailable'), 503)]:
            self.service.search.side_effect = error
            response = self.client.post('/music-services/bandcamp/search/', json={'query': 'Track'})
            self.assertEqual(response.status_code, status)
