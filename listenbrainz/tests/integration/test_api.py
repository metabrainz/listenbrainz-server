import json
import time
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

from brainzutils import cache
from psycopg2.extras import execute_values
import requests_mock
from sqlalchemy import text

import listenbrainz.db.user as db_user
from listenbrainz.db import listens as listens_db
import listenbrainz.db.user_relationship as db_user_relationship
from data.model.external_service import ExternalServiceType
from listenbrainz.listenstore.utils import delete_listens
from listenbrainz.tests.integration import ListenAPIIntegrationTestCase
from listenbrainz.webserver import redis_connection, listenstore_connection
from listenbrainz.webserver.listens_cache import _get_listens_cache_key
from listenbrainz.webserver.utils import REJECT_LISTENS_WITHOUT_EMAIL_ERROR
from listenbrainz.webserver.views.api_tools import is_valid_uuid, DEFAULT_ITEMS_PER_GET, MAX_STRING_SIZE
import listenbrainz.db.external_service_oauth as db_oauth
from listenbrainz.webserver.views.playlist_api import PLAYLIST_EXTENSION_URI, PlaylistAPIXMLError
from listenbrainz.webserver.views.metadata_api import make_acrr_input


class APITestCase(ListenAPIIntegrationTestCase):

    def setUp(self):
        super(APITestCase, self).setUp()
        self.followed_user = db_user.get_or_create(self.db_conn, 3, 'followed_user')
        self.follow_user_url = self.custom_url_for("social_api_v1.follow_user",
                                                   user_name=self.followed_user["musicbrainz_id"])
        self.follow_user_headers = {'Authorization': 'Token {}'.format(self.user['auth_token'])}
        cache._r.flushall()

    def insert_lb_radio_data(self):

        with open(self.path_to_data_file('similar_artist_db_data_for_api_test.json'), 'r') as f:
            similar_artists = json.loads(f.read())

        with open(self.path_to_data_file('mb_artist_metadata_cache.json'), 'r') as f:
            artist_cache = json.loads(f.read())

        with open(self.path_to_data_file('top_recording_db_data_for_api_test.json'), 'r') as f:
            top_recordings = json.loads(f.read())

        with self.listens_conn.connection.cursor() as curs:
            curs.execute("DROP TABLE IF EXISTS similarity.artist")
            curs.execute("CREATE TABLE similarity.artist (mbid0 uuid, mbid1 uuid, score integer)")
            query = "INSERT INTO similarity.artist (mbid0, mbid1, score) VALUES %s"
            execute_values(curs, query, similar_artists, template=None)

            curs.execute("DROP TABLE IF EXISTS popularity.top_recording")
            curs.execute("""CREATE TABLE popularity.top_recording (artist_mbid uuid, recording_mbid uuid,
                                         total_listen_count integer, total_user_count integer)""")
            query = "INSERT INTO popularity.top_recording (artist_mbid, recording_mbid, total_listen_count, total_user_count) VALUES %s"
            execute_values(curs, query, top_recordings, template=None)

            curs.execute("DROP TABLE IF EXISTS popularity.mlhd_top_recording")
            curs.execute("""CREATE TABLE popularity.mlhd_top_recording (artist_mbid uuid, recording_mbid uuid,
                                         total_listen_count integer, total_user_count integer)""")

            self.listens_conn.connection.commit()

        with self.listens_conn.connection.cursor() as curs:
            curs.execute("DROP TABLE IF EXISTS mapping.mb_artist_metadata_cache")
            curs.execute("""CREATE TABLE mapping.mb_artist_metadata_cache (
                                            dirty boolean,
                                            last_updated timestamp with time zone default now(),
                                            artist_mbid uuid,
                                            artist_data jsonb,
                                            tag_data jsonb,
                                            release_group_data jsonb)""")
            query = "INSERT INTO mapping.mb_artist_metadata_cache (dirty, artist_mbid, artist_data, tag_data, release_group_data) VALUES %s"
            execute_values(curs, query, artist_cache, template=None)
            self.listens_conn.connection.commit()

    def test_get_listens_invalid_count(self):
        """If the count argument is negative, the API should raise HTTP 400"""
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(url, query_string={'count': '-1'})
        self.assert400(response)

    def test_get_listens_ts_order(self):
        """If min_ts is greater than max_ts, the API should raise HTTP 400"""
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(
            url, query_string={'max_ts': '1400000000', 'min_ts': '1500000000'})
        self.assert400(response)

    def test_get_listens_ts_out_of_range(self):
        """A timestamp too large for the platform should give HTTP 400, not 500"""
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(url, query_string={'max_ts': '99999999999999999999'})
        self.assert400(response)

    @patch("listenbrainz.webserver.listenstore_connection.store", None)
    def test_get_listens_store_unavailable(self):
        """Check that an error message is returned if the listenstore is unavailable"""
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(url)
        self.assertStatus(response, 503)

    def test_get_listens_invalid_ua(self):
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(url, headers={"User-Agent": "foobar (lovable.dev)"})
        self.assert400(response)
        self.assertEqual(
            response.json["message"],
            "Please contact support@metabrainz.org for assistance."
        )
        response = self.client.get(url, headers={"User-Agent": "foobar"})
        self.assert200(response)

    def test_get_listens(self):
        """ Test to make sure that the api sends valid listens on get requests.
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        # send a listen
        ts = int(time.time())
        payload['payload'][0]['listened_at'] = ts
        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(
            url, 1, query_string={'count': '1'})
        data = json.loads(response.data)['payload']

        self.assert200(response)

        # make sure user id is correct
        self.assertEqual(data['user_id'], self.user['musicbrainz_id'])

        # make sure that count is 1 and list also contains 1 listen
        self.assertEqual(data['count'], 1)
        self.assertEqual(len(data['listens']), 1)

        # make sure timestamp is the same as sent
        sent_time = payload['payload'][0]['listened_at']
        self.assertEqual(data['listens'][0]['listened_at'], sent_time)
        self.assertEqual(data['listens'][0]
                         ['track_metadata']['track_name'], 'Fade')
        self.assertEqual(data['listens'][0]['track_metadata']
                         ['artist_name'], 'Kanye West')
        self.assertEqual(data['listens'][0]['track_metadata']
                         ['release_name'], 'The Life of Pablo')
        self.assertEqual(data['listens'][0]['track_metadata']
                         ['additional_info']['music_service'], 'spotify.com')

        # make sure that artist msid, release msid and recording msid are present in data
        self.assertTrue(is_valid_uuid(data['listens'][0]['recording_msid']))

        # check for latest and oldest  listen timestamp
        self.assertEqual(data['latest_listen_ts'], ts)
        self.assertEqual(data['oldest_listen_ts'], ts)

        # request with min_ts should work
        response = self.client.get(
            url, query_string={'min_ts': int(time.time())})
        self.assert200(response)

        # request with max_ts lesser than the timestamp of the submitted listen
        # should not send back any listens, should report a good latest_listen timestamp
        response = self.client.get(url, query_string={'max_ts': ts - 2})
        self.assert200(response)
        self.assertListEqual(response.json['payload']['listens'], [])
        self.assertEqual(response.json['payload']['latest_listen_ts'], ts)
        self.assertEqual(response.json['payload']['oldest_listen_ts'], ts)

        # test request with both max_ts and min_ts is working
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])

        response = self.client.get(
            url, query_string={'max_ts': ts + 1000, 'min_ts': ts - 1000})
        self.assert200(response)
        data = json.loads(response.data)['payload']

        self.assertEqual(data['user_id'], self.user['musicbrainz_id'])

        self.assertEqual(data['count'], 1)
        self.assertEqual(len(data['listens']), 1)

        sent_time = payload['payload'][0]['listened_at']
        self.assertEqual(data['listens'][0]['listened_at'], sent_time)
        self.assertEqual(data['listens'][0]
                         ['track_metadata']['track_name'], 'Fade')
        self.assertEqual(data['listens'][0]['track_metadata']
                         ['artist_name'], 'Kanye West')
        self.assertEqual(data['listens'][0]['track_metadata']
                         ['release_name'], 'The Life of Pablo')

        url = self.custom_url_for('api_v1.get_listen_count',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(url)
        self.assert200(response)
        data = json.loads(response.data)['payload']
        self.assertEqual(data['count'], 1)

        url = self.custom_url_for('api_v1.get_listen_count', user_name="sir_dumpsterfire")
        response = self.client.get(url)
        self.assert404(response)

    def test_get_listens_order(self):
        """ Test to make sure that the api sends listens in valid order.
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        # send three listens
        ts = 1400000000
        user = db_user.get_or_create(self.db_conn, 1, 'test_order')
        for i in range(3):
            payload['payload'][0]['listened_at'] = ts + (100 * i)
            response = self.send_data(payload, user, wait_for_writer=True)
            self.assert200(response)
            self.assertEqual(response.json['status'], 'ok')

        expected_count = 3
        url = self.custom_url_for('api_v1.get_listens', user_name=user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(url, expected_count)
        data = json.loads(response.data)['payload']

        self.assert200(response)
        self.assertEqual(data['count'], expected_count)
        self.assertEqual(data['listens'][0]['listened_at'], 1400000200)
        self.assertEqual(data['listens'][1]['listened_at'], 1400000100)
        self.assertEqual(data['listens'][2]['listened_at'], 1400000000)

        # Fetch the listens with from_ts and make sure the order is descending
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.client.get(
            url, query_string={'count': '3', 'from_ts': ts - 500})
        self.assert200(response)
        data = json.loads(response.data)['payload']

        self.assertEqual(data['count'], expected_count)
        self.assertEqual(data['listens'][0]['listened_at'], 1400000200)
        self.assertEqual(data['listens'][1]['listened_at'], 1400000100)
        self.assertEqual(data['listens'][2]['listened_at'], 1400000000)

    def test_zero_listens_payload(self):
        """ Test that API returns 400 for payloads with no listens
        """

        for listen_type in ('single', 'playing_now', 'import'):
            payload = {
                'listen_type': listen_type,
                'payload': [],
            }
            response = self.send_data(payload)
            self.assert400(response)

    def test_payload_is_not_list(self):
        """ Test that API returns 400 for payloads with no listens
        """
        for listen_type in ('single', 'playing_now', 'import'):
            data = {
                'listen_type': listen_type,
                'payload': {},
            }
            response = self.send_data(data)
            self.assert400(response)
            self.assertEqual('The payload in the JSON document should be'
                             ' a list of listens.', response.json['error'])

    def test_submit_listens_rejects_top_level_recording_msid(self):
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            data = json.load(f)

        for listen_type in ('single', 'import'):
            for recording_msid in ('03dcc65c-0e01-4f25-aa1f-0f469d10e2ad', 'not-a-uuid'):
                with self.subTest(listen_type=listen_type, recording_msid=recording_msid):
                    data['listen_type'] = listen_type
                    data['payload'][0]['recording_msid'] = recording_msid
                    response = self.send_data(data)
                    self.assert400(response)
                    self.assertEqual(
                        response.json['error'],
                        'JSON document may only contain listened_at and track_metadata top level keys',
                    )

    def test_top_level_json_is_not_dict(self):
        for data in (1, False, None, [2, 3], "foobar"):
            response = self.send_data(data)
            self.assert400(response)
            self.assertEqual("Invalid JSON document submitted. Top level of JSON "
                             "document should be a json object.", response.json["error"])

    def test_unauthorized_submission(self):
        """ Test for checking that unauthorized submissions return 401
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        # request with no authorization header
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assert401(response)
        self.assertEqual(response.json['code'], 401)

        # request with invalid authorization header
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Token testtokenplsignore'},
            content_type='application/json'
        )
        self.assert401(response)
        self.assertEqual(response.json['code'], 401)

    def test_reject_listens_without_verified_email(self):
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        old_reject_setting = self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"]
        try:
            self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"] = True
            response = self.send_data(payload)
            self.assert401(response)
            self.assertEqual(response.json["error"], REJECT_LISTENS_WITHOUT_EMAIL_ERROR)
        finally:
            self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"] = old_reject_setting

    def test_valid_single(self):
        """ Test for valid submissioon of listen_type listen """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

    def test_single_more_than_one_listen(self):
        """ Test for an invalid submission which has listen_type 'single' but
            more than one listen in payload
        """
        with open(self.path_to_data_file('single_more_than_one_listen.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
    
    def test_playlist_api_xml_error(self):

        # Making a request that would trigger the error
        response = self.client.get('/1/playlist/-6924291-8b14-726253c14f12/xspf')
        self.assertEqual(response.status_code, 400)

        # Checkinging if the response is in XML format and contains the correct error message and code
        expected_xml = """
<?xml version="1.0" encoding="utf-8"?>
<playlist_error>
<error code="400">Provided playlist ID is invalid.</error>
</playlist_error>
""".strip()

        first_xml_str = ''.join(response.data.decode('utf-8').split())
        second_xml_str = ''.join(expected_xml.split())
        self.assertEqual(first_xml_str, second_xml_str)

    def test_playlist_api_xml_auth_error(self):
        # Testing for 401: Authorization Error
        playlist = {
            "playlist": {
                "title": "you're a person",
                "extension": {
                     PLAYLIST_EXTENSION_URI: {
                         "public": True,
                    }
                }
            }
        }

        response_post = self.client.post(
            self.custom_url_for("playlist_api_v1.create_playlist"),
            json=playlist,
            headers={"Authorization": "Token {}".format(self.user["auth_token"])}
        )
        playlist_mbid = response_post.json["playlist_mbid"]

        r = self.client.get(
            self.custom_url_for('playlist_api_v1.get_playlist_xspf', playlist_mbid=playlist_mbid),
            headers={'Authorization': 'Token testtokenplsignore'}
        )
        self.assertEqual(r.status_code, 401)

        expected_error_xml = """
<?xml version="1.0" encoding="utf-8"?>
<playlist_error>
<error code="401">Invalid authorization token.</error>
</playlist_error>
""".strip().replace('\n', '').replace('    ', '')
        
        first_xml_str_auth = ''.join(r.data.decode('utf-8').split())
        second_xml_str_auth = ''.join(expected_error_xml.split())
        self.assertEqual(first_xml_str_auth, second_xml_str_auth)

    def test_playlist_api_xml_internal_server_error(self):
        
        playlist = {
            "playlist": {
                "title": "you're a person",
                "extension": {
                     PLAYLIST_EXTENSION_URI: {
                         "public": True,
                    }
                }
            }
        }

        response_post = self.client.post(
            self.custom_url_for("playlist_api_v1.create_playlist"),
            json=playlist,
            headers={"Authorization": "Token {}".format(self.user["auth_token"])}
        )
        playlist_mbid = response_post.json["playlist_mbid"]

        with patch('listenbrainz.webserver.views.playlist_api.fetch_playlist_recording_metadata') as mock_fetch_metadata:
            mock_fetch_metadata.side_effect = PlaylistAPIXMLError("Internal server error occurred.")

            # Request that would trigger mocked error
            response = self.client.get(f'/1/playlist/{playlist_mbid}/xspf')

            # Assert that a 500 Internal Server Error is returned
            self.assertEqual(response.status_code, 500)

            # The expected XML error response
            expected_error_xml = """<?xml version="1.0" encoding="utf-8"?>
<playlist_error>
  <error code="500">Internal server error occurred.</error>
</playlist_error>"""
            
            actual_xml = response.data.decode('utf-8')
            self.assertEqual(actual_xml, expected_error_xml)

    def test_valid_playing_now(self):
        """ Test for valid submission of listen_type 'playing_now'
        """
        with open(self.path_to_data_file('valid_playing_now.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload, url_params={'return_msid': 'true'})
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')
        self.assertTrue(is_valid_uuid(response.json['recording_msid']))

        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assert200(r)
        self.assertEqual(r.json['payload']['count'], 1)

    def test_playing_now_with_duration(self):
        """ Test that playing now listens with durations expire
        """
        with open(self.path_to_data_file('playing_now_with_duration.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 1)
        self.assertEqual(r.json['payload']['listens'][0]
                         ['track_metadata']['track_name'], 'Fade')

        time.sleep(1.1)

        # should have expired by now
        r = self.client.get(self.custom_url_for('api_v1.get_playing_now', user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 0)

    def test_playing_now_with_duration_ms(self):
        """ Test that playing now submissions with duration_ms also expire
        """
        with open(self.path_to_data_file('playing_now_with_duration_ms.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 1)
        self.assertEqual(r.json['payload']['listens'][0]
                         ['track_metadata']['track_name'], 'Fade')

        time.sleep(1.1)

        # should have expired by now
        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 0)

    def test_playing_now_with_ts(self):
        """ Test for invalid submission of listen_type 'playing_now' which contains
            timestamp 'listened_at'
        """
        with open(self.path_to_data_file('playing_now_with_ts.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_playing_now_more_than_one_listen(self):
        """ Test for invalid submission of listen_type 'playing_now' which contains
            more than one listen in payload
        """
        with open(self.path_to_data_file('playing_now_more_than_one_listen.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_valid_import(self):
        """ Test for a valid submission of listen_type 'import'
        """
        with open(self.path_to_data_file('valid_import.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

    def test_too_large_listen(self):
        """ Test for invalid submission in which the overall size of the listens sent is more than
            10240 bytes
        """
        with open(self.path_to_data_file('too_large_listen.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertTrue("JSON document is too large." in response.json['error'])

        # This document is 45kb, increase it to over 10k kb
        payload['payload'] = payload['payload'] * 300
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertTrue("Payload too large." in response.json['error'])

    def test_too_many_listens(self):
        """ Test for invalid submission in which more than 1000 listens are in a single request
        """
        with open(self.path_to_data_file('valid_import.json'), 'r') as f:
            payload = json.load(f)

        # 2 messages in this file, * 500 to make more up to 1000
        payload['payload'] = payload['payload'] * 500 + payload['payload']
        self.assertEqual(len(payload['payload']), 1002)

        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertTrue("Too many listens" in response.json['error'])

    def test_empty_track_name(self):
        """ Test for invalid submission in which a listen contains an empty track name
        """
        with open(self.path_to_data_file('empty_track_name.json'), 'r') as f:
            payload = json.load(f)

        del payload["payload"][0]["track_metadata"]["track_name"]
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_invalid_release_name(self):
        with open(self.path_to_data_file('invalid_release_name.json'), 'r') as f:
            payload = json.load(f)

        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual(response.json['error'], "track_metadata.release_name must be a single string.")

    def test_empty_release_name_stripped(self):
        """Test that an empty or whitespace-only release_name is stripped and the listen is accepted."""
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        payload['payload'][0]['track_metadata']['release_name'] = '   '
        ts = int(time.time())
        payload['payload'][0]['listened_at'] = ts
        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)

        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(
            url, 1, query_string={'count': '1'})
        data = json.loads(response.data)['payload']
        self.assertNotIn('release_name', data['listens'][0]['track_metadata'])

    def test_bad_track_name_format(self):
        """Test for invalid submission in which a listen has a track_name field but it's not a string"""
        with open(self.path_to_data_file('empty_track_name.json'), 'r') as f:
            payload = json.load(f)
            payload["payload"][0]["track_metadata"]["track_name"] = []
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

        payload["payload"][0]["track_metadata"]["track_name"] = 1
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_empty_artist_name(self):
        """ Test for invalid submission in which a listen contains an empty artist name
        """
        with open(self.path_to_data_file('empty_artist_name.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

        del payload["payload"][0]["track_metadata"]["artist_name"]
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_bad_artist_name_format(self):
        """ Test for invalid submission in which a listen has a artist_name field but it's not a string
        """
        with open(self.path_to_data_file('empty_artist_name.json'), 'r') as f:
            payload = json.load(f)
            payload["payload"][0]["track_metadata"]["artist_name"] = None

        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

        payload["payload"][0]["track_metadata"]["artist_name"] = None
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_too_many_tags_in_listen(self):
        """ Test for invalid submission in which a listen contains more than the allowed
            number of tags in additional_info.
        """
        with open(self.path_to_data_file('too_many_tags.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_too_long_tag(self):
        """ Test for invalid submission in which a listen contains a tag of length > 64
        """
        with open(self.path_to_data_file('too_long_tag.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_metadata_field_within_max_length(self):
        """ Test for valid submission in which track_name, artist_name and release_name are
            just under or exactly MAX_STRING_SIZE bytes long
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)

        for size in (MAX_STRING_SIZE - 1, MAX_STRING_SIZE):
            for key in ('track_name', 'artist_name', 'release_name'):
                payload['payload'][0]['track_metadata'][key] = 'a' * size
            response = self.send_data(payload)
            self.assert200(response)
            self.assertEqual(response.json['status'], 'ok')

    def test_too_long_metadata_field(self):
        """ Test for invalid submission in which track_name, artist_name or release_name is
            longer than MAX_STRING_SIZE bytes
        """
        for key in ('track_name', 'artist_name', 'release_name'):
            with open(self.path_to_data_file('valid_single.json'), 'r') as f:
                payload = json.load(f)
            payload['payload'][0]['track_metadata'][key] = 'a' * (MAX_STRING_SIZE + 1)
            response = self.send_data(payload)
            self.assert400(response)
            self.assertEqual(response.json['code'], 400)
            self.assertEqual(response.json['error'], f"field track_metadata.{key} is too long, must be at most "
                                                     f"{MAX_STRING_SIZE} bytes.")

    def test_too_long_metadata_field_multibyte(self):
        """ Test for invalid submission in which a metadata field has fewer than MAX_STRING_SIZE
            characters but is longer than MAX_STRING_SIZE bytes when encoded as UTF-8
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)
        # U+266B is 3 bytes in UTF-8
        track_name = '\u266b' * (MAX_STRING_SIZE // 3 + 1)
        self.assertLess(len(track_name), MAX_STRING_SIZE)
        self.assertGreater(len(track_name.encode('utf-8')), MAX_STRING_SIZE)
        payload['payload'][0]['track_metadata']['track_name'] = track_name
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual(response.json['error'], f"field track_metadata.track_name is too long, must be at most "
                                                 f"{MAX_STRING_SIZE} bytes.")

    def test_track_number_within_max_length(self):
        """ Test for valid submission in which additional_info.track_number is exactly MAX_STRING_SIZE bytes
            long when stored
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)
        track_number = '1' * MAX_STRING_SIZE
        payload['payload'][0]['listened_at'] = int(time.time())
        payload['payload'][0]['track_metadata']['additional_info'] = {'track_number': track_number}
        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        url = self.custom_url_for('api_v1.get_listens', user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(url, 1, query_string={'count': '1'})
        listen = response.json['payload']['listens'][0]
        self.assertEqual(listen['track_metadata']['additional_info']['track_number'], track_number)
        self.assertTrue(is_valid_uuid(listen['recording_msid']))

    def test_too_long_track_number(self):
        """ Test for invalid submission in which additional_info.track_number is longer than MAX_STRING_SIZE
            bytes when stored
        """
        error = f"field track_metadata.additional_info.track_number is too long, must be at most " \
                f"{MAX_STRING_SIZE} bytes."
        # a non-string track_number is stored as str(track_number), so its length is checked in that form
        for track_number in ('1' * (MAX_STRING_SIZE + 1), ['1' * (MAX_STRING_SIZE - 2)]):
            with open(self.path_to_data_file('valid_single.json'), 'r') as f:
                payload = json.load(f)
            payload['payload'][0]['track_metadata']['additional_info'] = {'track_number': track_number}
            response = self.send_data(payload)
            self.assert400(response)
            self.assertEqual(response.json['code'], 400)
            self.assertEqual(response.json['error'], error)

    def test_invalid_tags_shape(self):
        with open(self.path_to_data_file('valid_playing_now.json'), 'r') as f:
            payload = json.load(f)

        for tags in (None, 'rock', {'tag': 'rock'}, [1], [['rock']]):
            with self.subTest(tags=tags):
                payload['payload'][0]['track_metadata']['additional_info'] = {'tags': tags}
                response = self.send_data(payload)
                self.assert400(response)
                self.assertIn('track_metadata.additional_info.tags', response.json['error'])

    def test_missing_track_metadata(self):
        """ Test for invalid submission in which a listen does not contain track_metadata field """
        with open(self.path_to_data_file('invalid_listen_missing_track_metadata.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_null_track_metadata(self):
        """ Test for invalid submission in which a listen has null track_metadata field """
        with open(self.path_to_data_file('invalid_listen_null_track_metadata.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_invalid_additional_info(self):
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        for additional_info in (None, [], "invalid", 1):
            with self.subTest(additional_info=additional_info):
                payload['payload'][0]['track_metadata']['additional_info'] = additional_info
                response = self.send_data(payload)
                self.assert400(response)
                self.assertEqual(response.json['error'], "track_metadata.additional_info must be an object.")

    def test_non_object_listen(self):
        for listen_type in ('single', 'import', 'playing_now'):
            for listen in (1, 'track', ['track']):
                with self.subTest(listen_type=listen_type, listen=listen):
                    response = self.send_data({'listen_type': listen_type, 'payload': [listen]})
                    self.assert400(response)
                    self.assertEqual(response.json['error'], 'Listen must be an object.')

    def test_non_object_track_metadata(self):
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        for track_metadata in ([], 'track', 1):
            with self.subTest(track_metadata=track_metadata):
                payload['payload'][0]['track_metadata'] = track_metadata
                response = self.send_data(payload)
                self.assert400(response)
                self.assertEqual(response.json['error'], 'track_metadata must be an object.')

    def test_nan_in_json(self):
        """ Test for invalid submission in which a listen has null listened_at field """
        with open(self.path_to_data_file('invalid_listen_nan_in_json.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)

    def test_null_listened_at(self):
        """ Test for invalid submission in which a listen has null listened_at field """
        with open(self.path_to_data_file('invalid_listen_null_listened_at.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_invalid_release_mbid(self):
        """ Test for invalid submission in which a listen contains an invalid release_mbid
            in additional_info
        """
        with open(self.path_to_data_file('invalid_release_mbid.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_invalid_artist_mbid(self):
        """ Test for invalid submission in which a listen contains an invalid artist_mbid
            in additional_info
        """
        with open(self.path_to_data_file('invalid_artist_mbid.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_invalid_recording_mbid(self):
        """ Test for invalid submission in which a listen contains an invalid recording_mbid
            in additional_info
        """
        with open(self.path_to_data_file('invalid_recording_mbid.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)

    def test_multi_duration(self):
        """ Test for duration and duration_ms both given """
        with open(self.path_to_data_file('multi_duration.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('JSON document should not contain both duration and duration_ms.',
                         response.json['error'])

    def test_multi_duration_played(self):
        """ Test for duration_played and duration_played_ms both given """
        with open(self.path_to_data_file('multi_duration.json'), 'r') as f:
            payload = json.load(f)
        payload["payload"][0]["track_metadata"]["additional_info"] = {
            "duration_played": 120,
            "duration_played_ms": 120000,
        }
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('JSON document should not contain both duration_played and duration_played_ms.',
                         response.json['error'])

    def test_invalid_duration(self):
        """ Test for error on invalid duration """
        with open(self.path_to_data_file('invalid_duration.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration is invalid, should be a positive integer.',
                         response.json['error'])

        payload["payload"][0]["track_metadata"]["additional_info"]["duration"] = 5345029000
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration is too large, max permitted value is 2073600', response.json['error'])

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_ms"] = 53450290000
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration_ms is too large, max permitted value is 2073600000',
                         response.json['error'])

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration_ms"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"] = 5345029000
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration_played is too large, max permitted value is 2073600',
                         response.json['error'])

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played_ms"] = 53450290000
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration_played_ms is too large, max permitted value is 2073600000',
                         response.json['error'])

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration_played_ms"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"] = -10
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration_played is invalid, should be a positive integer.',
                         response.json['error'])

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played_ms"] = -1000
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for duration_played_ms is invalid, should be a positive integer.',
                         response.json['error'])

    def test_infinite_duration(self):
        """ An infinite duration such as "inf" or "1e400" should give HTTP 400, not 500 """
        with open(self.path_to_data_file('valid_duration.json'), 'r') as f:
            payload = json.load(f)
        payload["payload"][0]["track_metadata"]["additional_info"].pop("duration_ms", None)
        for duration in ["inf", "1e400"]:
            payload["payload"][0]["track_metadata"]["additional_info"]["duration"] = duration
            response = self.send_data(payload)
            self.assert400(response)
            self.assertEqual('Value for duration is invalid, should be a positive integer.',
                             response.json['error'])

    def test_valid_duration(self):
        """ Test for valid submission in which a listen contains a valid duration_ms field
            in additional_info
        """
        with open(self.path_to_data_file('valid_duration.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"] = 180
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        del payload["payload"][0]["track_metadata"]["additional_info"]["duration_played"]
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_played_ms"] = 180000
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

    def test_string_duration_conversion(self):
        """Test that api converts string durations to integer if possible (but users are discouraged from doing this)"""
        with open(self.path_to_data_file('valid_duration.json'), 'r') as f:
            payload = json.load(f)
        payload["payload"][0]["track_metadata"]["additional_info"]["duration_ms"] = "300000"

        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        url = self.custom_url_for('api_v1.get_listens', user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(url, 1, query_string={'count': '1'})
        self.assert200(response)
        self.assertEqual(300000,
                         response.json["payload"]["listens"][0]["track_metadata"]["additional_info"]["duration_ms"])

    def test_unicode_null_error(self):
        with open(self.path_to_data_file('listen_having_unicode_null.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual(response.json['error'], '\x00Fade contains a unicode null')

    def test_additional_info(self):
        """ Test to make sure that user generated data present in additional_info field
            of listens is preserved
        """
        with open(self.path_to_data_file('additional_info.json'), 'r') as f:
            payload = json.load(f)

        payload['payload'][0]['listened_at'] = 1280258690
        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        expected_length = 1
        url = self.custom_url_for('api_v1.get_listens',
                                  user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(
            url, expected_length, query_string={'count': '1'})
        data = json.loads(response.data)['payload']

        self.assert200(response)
        self.assertEqual(len(data['listens']), expected_length)
        sent_additional_info = payload['payload'][0]['track_metadata']['additional_info']
        received_additional_info = data['listens'][0]['track_metadata']['additional_info']
        self.assertEqual(
            sent_additional_info['best_song'], received_additional_info['best_song'])
        self.assertEqual(
            sent_additional_info['link1'], received_additional_info['link1'])
        self.assertEqual(
            sent_additional_info['link2'], received_additional_info['link2'])
        self.assertEqual(
            sent_additional_info['other_stuff'], received_additional_info['other_stuff'])
        self.assertEqual(
            sent_additional_info['nested']['info'], received_additional_info['nested.info'])
        self.assertListEqual(
            sent_additional_info['release_type'], received_additional_info['release_type'])
        self.assertEqual(
            sent_additional_info['spotify_id'], received_additional_info['spotify_id'])
        self.assertEqual(
            sent_additional_info['isrc'], received_additional_info['isrc'])
        self.assertEqual(
            sent_additional_info['tracknumber'], received_additional_info['tracknumber'])
        self.assertEqual(
            sent_additional_info['release_group_mbid'], received_additional_info['release_group_mbid'])
        self.assertListEqual(
            sent_additional_info['work_mbids'], received_additional_info['work_mbids'])
        self.assertListEqual(
            sent_additional_info['artist_mbids'], received_additional_info['artist_mbids'])
        self.assertListEqual(
            sent_additional_info['non_official_list'], received_additional_info['non_official_list'])

        self.assertNotIn('track_name', sent_additional_info)
        self.assertNotIn('artist_name', sent_additional_info)
        self.assertNotIn('release_name', sent_additional_info)

    def test_additional_info_invalid_mbids(self):
        """ Test mbid fields with [], "", null values are dropped without error """
        with open(self.path_to_data_file('invalid_mbid_listens.json'), 'r') as f:
            payload = json.load(f)
        payload['payload'][1]['track_metadata']['additional_info']['artist_mbids'].extend([False, 0])
        response = self.send_data(payload, wait_for_writer=True)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        url = self.custom_url_for('api_v1.get_listens', user_name=self.user['musicbrainz_id'])
        response = self.wait_for_query_to_have_items(url, num_items=2, query_string={'count': '2'})
        listens = json.loads(response.data)['payload']['listens']

        additional_info = listens[0]['track_metadata']['additional_info']
        self.assertEqual(["ac4f356f-23e5-40ab-990e-da7e34b65d6e"], additional_info["artist_mbids"])

        additional_info = listens[1]['track_metadata']['additional_info']
        self.assertNotIn("recording_mbid", additional_info)
        self.assertNotIn("artist_mbids", additional_info)
        self.assertNotIn("release_mbid", additional_info)
        self.assertNotIn("work_mbids", additional_info)
        self.assertEqual("2cfad207-3f55-4aec-8120-86cf66e34d59", additional_info["release_group_mbid"])

    def test_invalid_mbid_array_shape(self):
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        mbid = 'ac4f356f-23e5-40ab-990e-da7e34b65d6e'
        for key in ('artist_mbids', 'work_mbids'):
            for value in (mbid, {mbid: 'example'}, [1]):
                with self.subTest(key=key, value=value):
                    payload['payload'][0]['track_metadata']['additional_info'] = {key: value}
                    response = self.send_data(payload)
                    self.assert400(response)
                    self.assertIn(key, response.json['error'])

    def test_similar_users(self):

        response = self.client.get(
            self.custom_url_for('api_v1.get_similar_users', user_name='my_dear_muppet'))
        self.assert404(response)

        with self.db_conn.connection.cursor() as curs:
            data = {self.user2['id']: 0.123}
            curs.execute("""INSERT INTO recommendation.similar_user VALUES (%s, %s)""",
                         (self.user['id'], json.dumps(data)))
        self.db_conn.commit()

        response = self.client.get(
            self.custom_url_for('api_v1.get_similar_users', user_name=self.user['musicbrainz_id']))
        self.assert200(response)
        data = json.loads(response.data)['payload']
        self.assertEqual(data[0]['user_name'], self.user2['musicbrainz_id'])
        self.assertEqual(data[0]['similarity'], 0.123)

        response = self.client.get(self.custom_url_for(
            'api_v1.get_similar_to_user', user_name=self.user['musicbrainz_id'], other_user_name="muppet"))
        self.assert404(response)

        response = self.client.get(self.custom_url_for(
            'api_v1.get_similar_to_user', user_name=self.user['musicbrainz_id'],
            other_user_name=self.user2['musicbrainz_id']))
        self.assert200(response)
        data = json.loads(response.data)['payload']
        self.assertEqual(data['user_name'], self.user2['musicbrainz_id'])
        self.assertEqual(data['similarity'], .123)

    def test_similar_to_user_missing_similarity(self):
        """An existing user absent from a nonempty similarity list returns 204."""
        with self.db_conn.connection.cursor() as curs:
            data = {self.user2['id']: 0.123}
            curs.execute("""INSERT INTO recommendation.similar_user VALUES (%s, %s)""",
                         (self.user['id'], json.dumps(data)))
        self.db_conn.commit()

        # Fetch similarity for a third user for which there is no data
        response = self.client.get(self.custom_url_for(
            'api_v1.get_similar_to_user', user_name=self.user['musicbrainz_id'],
            other_user_name=self.followed_user['musicbrainz_id']))

        self.assertStatus(response, 204)

    def test_latest_import(self):
        """ Test for api.latest_import """

        # initially the value of latest_import will be 0
        response = self.client.get(self.custom_url_for('api_v1.latest_import'), query_string={
            'user_name': self.user['musicbrainz_id']})
        self.assert200(response)
        data = json.loads(response.data)
        self.assertEqual(data['musicbrainz_id'], self.user['musicbrainz_id'])
        self.assertEqual(data['latest_import'], 0)

        # now an update
        val = int(time.time())
        response = self.client.post(
            self.custom_url_for('api_v1.latest_import'),
            data=json.dumps({'ts': val}),
            headers={'Authorization': 'Token {token}'.format(
                token=self.user['auth_token'])}
        )
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        # now the value must have changed
        response = self.client.get(self.custom_url_for('api_v1.latest_import'), query_string={
            'user_name': self.user['musicbrainz_id']})
        self.assert200(response)
        data = json.loads(response.data)
        self.assertEqual(data['musicbrainz_id'], self.user['musicbrainz_id'])
        self.assertEqual(data['latest_import'], val)

    def test_latest_import_unauthorized(self):
        """ Test for invalid tokens passed to user.latest_import view"""

        val = int(time.time())
        response = self.client.post(
            self.custom_url_for('api_v1.latest_import'),
            data=json.dumps({'ts': val}),
            headers={'Authorization': 'Token thisisinvalid'}
        )
        self.assert401(response)
        self.assertEqual(response.json['code'], 401)

    def test_latest_import_unknown_user(self):
        """Tests api.latest_import without a valid username"""
        response = self.client.get(
            self.custom_url_for('api_v1.latest_import'), query_string={'user_name': ''})
        self.assert404(response)
        self.assertEqual(response.json['code'], 404)

    def test_multiple_artist_names(self):
        """ Tests multiple artist names in artist_name field of data """

        with open(self.path_to_data_file('artist_name_list.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('track_metadata.artist_name must be a single string.',
                         response.json['error'])

    def test_too_high_timestamps(self):
        """ Tests for timestamps greater than current time """

        with open(self.path_to_data_file('timestamp_in_ns.json'), 'r') as f:
            payload = json.load(f)
        payload['listened_at'] = int(time.time()) * 10 ** 9
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual(
            'Value for key listened_at is too high.', response.json['error'])

    def test_too_low_timestamps(self):
        """ Tests for timestamps earlier than last.fm founding year """
        with open(self.path_to_data_file('timestamp_before_lfm_founding.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert400(response)
        self.assertEqual(response.json['code'], 400)
        self.assertEqual('Value for key listened_at is too low. listened_at timestamp should be'
                         ' greater than 1033410600 (2002-10-01 00:00:00 UTC).', response.json['error'])

    def test_invalid_token_validation(self):
        """Sends an invalid token to api.validate_token"""
        url = self.custom_url_for('api_v1.validate_token')
        response = self.client.get(url, query_string={"token": "invalidtoken"})
        self.assert200(response)
        self.assertEqual(response.json['code'], 200)
        self.assertEqual('Token invalid.', response.json['message'])
        self.assertFalse(response.json['valid'])
        self.assertNotIn('user_name', response.json)

    def test_valid_token_validation(self):
        """Sends a valid token to api.validate_token"""
        url = self.custom_url_for('api_v1.validate_token')
        response = self.client.get(
            url, query_string={"token": self.user['auth_token']})
        self.assert200(response)
        self.assertEqual(response.json['code'], 200)
        self.assertEqual('Token valid.', response.json['message'])
        self.assertTrue(response.json['valid'])
        self.assertEqual(response.json['user_name'],
                         self.user['musicbrainz_id'])

    def test_token_validation_auth_header(self):
        """Sends a valid token to api.validate_token in the Authorization header"""
        url = self.custom_url_for('api_v1.validate_token')
        response = self.client.get(url, headers={
            "Authorization": "Token {}".format(self.user['auth_token'])
        })
        self.assert200(response)
        self.assertEqual(response.json['code'], 200)
        self.assertEqual('Token valid.', response.json['message'])
        self.assertTrue(response.json['valid'])
        self.assertEqual(response.json['user_name'], self.user['musicbrainz_id'])

    @requests_mock.Mocker()
    def test_oauth_invalid_access_token(self, mock_requests):
        """Test oauth access tokens for submit listens"""
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        mock_requests.post(self.app.config["OAUTH_INTROSPECTION_URL"], json={"active": False})
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Bearer meba_123'},
            content_type='application/json'
        )
        self.assert401(response)
        self.assertEqual(response.json["error"], "Invalid access token.")

        mock_requests.post(self.app.config["OAUTH_INTROSPECTION_URL"], json={
            "active": True,
            "client_id": "abc",
            "token_type": "Bearer",
            "metabrainz_user_id": 123,
            "scope": "profile",
            "sub": 123,
            "username": "lucifer",
            "issued_by": "https://metabrainz.org/",
            "expires_at": int(datetime(2023, 1, 2).timestamp()),
            "issued_at": int(datetime(2023, 1, 1).timestamp()),
        })
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Bearer meba_123'},
            content_type='application/json'
        )
        self.assert401(response)
        self.assertEqual(response.json["error"], "Invalid access token.")

        mock_requests.post(self.app.config["OAUTH_INTROSPECTION_URL"], json={
            "active": True,
            "client_id": "abc",
            "token_type": "Bearer",
            "metabrainz_user_id": 123,
            "scope": "profile",
            "sub": 123,
            "username": "lucifer",
            "issued_by": "https://metabrainz.org/",
            "expires_at": int((datetime.now() + timedelta(hours=1)).timestamp()),
            "issued_at": int(datetime.now().timestamp()),
        })
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Bearer meba_123'},
            content_type='application/json'
        )
        self.assert401(response)
        self.assertEqual(response.json["error"], "Insufficient scope.")

    @requests_mock.Mocker()
    def test_oauth_valid_access_token(self, mock_requests):
        """Test that a valid MetaBrainz access token authenticates the user.

        The introspection response puts the numeric MetaBrainz account id in
        "sub" and the MusicBrainz username in "username", so the user lookup has
        to use the latter.
        """
        with open(self.path_to_data_file('valid_single.json'), 'r') as f:
            payload = json.load(f)

        mock_requests.post(self.app.config["OAUTH_INTROSPECTION_URL"], json={
            "active": True,
            "client_id": "abc",
            "token_type": "Bearer",
            "metabrainz_user_id": 123,
            "scope": "profile listenbrainz:submit-listens",
            "sub": 123,
            "username": self.user["musicbrainz_id"],
            "issued_by": "https://metabrainz.org/",
            "expires_at": int((datetime.now() + timedelta(hours=1)).timestamp()),
            "issued_at": int(datetime.now().timestamp()),
        })
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Bearer meba_123'},
            content_type='application/json'
        )
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

    @requests_mock.Mocker()
    def test_oauth_client_credentials_token(self, mock_requests):
        """Client-credentials tokens have no username and cannot authenticate a user."""
        mock_requests.post(self.app.config["OAUTH_INTROSPECTION_URL"], json={
            "active": True,
            "client_id": "abc",
            "token_type": "Bearer",
            "scope": "",
            "sub": "-1",
            "issued_by": "https://metabrainz.org/",
            "expires_at": int((datetime.now() + timedelta(hours=1)).timestamp()),
            "issued_at": int(datetime.now().timestamp()),
        })
        # This endpoint does not require a scope, so authentication must reject
        # the missing user identity itself.
        response = self.client.post(
            self.custom_url_for('api_v1.delete_listen'),
            json={"listened_at": 1, "recording_msid": "d23f4719-9212-49f0-ad08-ddbfbfc50d6f"},
            headers={'Authorization': 'Bearer meba_123'},
        )
        self.assert401(response)
        self.assertEqual(response.json["error"], "Invalid authorization token.")

    def test_get_playing_now(self):
        """ Test for valid submission and retrieval of listen_type 'playing_now'
        """
        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name='thisuserdoesnotexist'))
        self.assert404(r)

        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 0)
        self.assertEqual(len(r.json['payload']['listens']), 0)

        with open(self.path_to_data_file('valid_playing_now.json'), 'r') as f:
            payload = json.load(f)
        response = self.send_data(payload)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertTrue(r.json['payload']['playing_now'])
        self.assertEqual(r.json['payload']['count'], 1)
        self.assertEqual(len(r.json['payload']['listens']), 1)
        self.assertEqual(r.json['payload']['user_id'],
                         self.user['musicbrainz_id'])
        self.assertEqual(r.json['payload']['listens'][0]
                         ['track_metadata']['artist_name'], 'Kanye West')
        self.assertEqual(r.json['payload']['listens'][0]
                         ['track_metadata']['release_name'], 'The Life of Pablo')
        self.assertEqual(r.json['payload']['listens'][0]
                         ['track_metadata']['track_name'], 'Fade')

    def test_delete_playing_now(self):
        """ Test for deleting playing_now status with client validation """
        delete_url = self.custom_url_for('api_v1.delete_playing_now')
        auth_headers = {'Authorization': 'Token {}'.format(self.user['auth_token'])}

        # Test 1: Delete when no playing_now exists (should succeed)
        response = self.client.post(delete_url, headers=auth_headers)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')
        self.assertEqual(response.json['message'], 'Playing now was already cleared')

        # Test 2: Submit a playing_now with a client name
        playing_now_payload = {
            "listen_type": "playing_now",
            "payload": [
                {
                    "track_metadata": {
                        "artist_name": "Kanye West",
                        "release_name": "The Life of Pablo",
                        "track_name": "Fade",
                        "additional_info": {
                            "submission_client": "BrainzPlayer"
                        }
                    }
                }
            ]
        }
        response = self.send_data(playing_now_payload)
        self.assert200(response)

        # Verify playing_now exists
        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 1)

        # Test 3: Delete with matching client (should succeed)
        response = self.client.post(
            delete_url,
            data=json.dumps({'client': 'BrainzPlayer'}),
            headers=auth_headers,
            content_type='application/json'
        )
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')
        self.assertEqual(response.json['message'], 'Playing now cleared successfully')

        # Verify playing_now is deleted
        r = self.client.get(self.custom_url_for('api_v1.get_playing_now',
                                                user_name=self.user['musicbrainz_id']))
        self.assertEqual(r.json['payload']['count'], 0)

        # Test 4: Submit another playing_now with different client
        playing_now_payload2 = {
            "listen_type": "playing_now",
            "payload": [
                {
                    "track_metadata": {
                        "artist_name": "The Beatles",
                        "track_name": "Hey Jude",
                        "additional_info": {
                            "submission_client": "SpotifyScrobbler"
                        }
                    }
                }
            ]
        }
        response = self.send_data(playing_now_payload2)
        self.assert200(response)

        # Test 5: Try to delete with non-matching client (should return 404)
        response = self.client.post(
            delete_url,
            data=json.dumps({'client': 'BrainzPlayer'}),
            headers=auth_headers,
            content_type='application/json'
        )
        self.assert404(response)

        # Test 6: Delete without specifying client (should delete unconditionally)
        response = self.client.post(delete_url, headers=auth_headers)
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')
        self.assertEqual(response.json['message'], 'Playing now cleared successfully')

        # Verify playing_now is deleted
        r = self.client.get(self.custom_url_for(
            'api_v1.get_playing_now', user_name=self.user['musicbrainz_id']
        ))
        self.assertEqual(r.json['payload']['count'], 0)

        # Test 7: Submit playing_now without submission_client
        playing_now_payload3 = {
            "listen_type": "playing_now",
            "payload": [
                {
                    "track_metadata": {
                        "artist_name": "Radiohead",
                        "track_name": "Creep"
                    }
                }
            ]
        }
        response = self.send_data(playing_now_payload3)
        self.assert200(response)

        # Test 8: Delete with a client when playing_now has no submission_client (should succeed)
        response = self.client.post(
            delete_url,
            data=json.dumps({'client': 'AnyClient'}),
            headers=auth_headers,
            content_type='application/json'
        )
        self.assert200(response)
        self.assertEqual(response.json['status'], 'ok')

    def test_delete_playing_now_errors(self):
        """ Test error cases for delete_playing_now endpoint """
        playing_now_payload = {
            "listen_type": "playing_now",
            "payload": [
                {
                    "track_metadata": {
                        "artist_name": "Kanye West",
                        "release_name": "The Life of Pablo",
                        "track_name": "Fade",
                        "additional_info": {
                            "submission_client": "BrainzPlayer"
                        }
                    }
                }
            ]
        }
        response = self.send_data(playing_now_payload)
        self.assert200(response)

        delete_url = self.custom_url_for('api_v1.delete_playing_now')
        auth_headers = {'Authorization': 'Token {}'.format(self.user['auth_token'])}

        # Test 1: Invalid JSON body
        response = self.client.post(
            delete_url,
            data='not valid json',
            headers=auth_headers,
            content_type='application/json'
        )
        self.assert400(response)

        # Test 2: client field is not a string
        response = self.client.post(
            delete_url,
            data=json.dumps({'client': 123}),
            headers=auth_headers,
            content_type='application/json'
        )
        self.assert400(response)
        self.assertIn('client', response.json['error'])

        # Test 3: No auth token
        response = self.client.post(delete_url)
        self.assert401(response)

    def test_delete_listen_not_logged_in(self):
        delete_listen_url = self.custom_url_for('api_v1.delete_listen')
        data = {
            "listened_at": 1486449409,
            "recording_msid": "2cfad207-3f55-4aec-8120-86cf66e34d59"
        }

        # send a request without auth_token
        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            content_type='application/json'
        )
        self.assert401(response)

        # send a request with invalid auth_token
        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            headers={'Authorization': 'Token {}'.format(
                "invalidtokenpleaseignore")},
            content_type='application/json'
        )
        self.assert401(response)

    def test_delete_listen_missing_keys(self):
        delete_listen_url = self.custom_url_for('api_v1.delete_listen')

        # send request without listened_at
        data = {
            "recording_msid": "2cfad207-3f55-4aec-8120-86cf66e34d59"
        }

        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            headers={'Authorization': 'Token {}'.format(
                self.user['auth_token'])},
            content_type='application/json'
        )
        self.assertStatus(response, 400)
        self.assertEqual(response.json["error"], "Listen timestamp missing.")

        # send request without recording_msid
        data = {
            "listened_at": 1486449409
        }

        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            headers={'Authorization': 'Token {}'.format(
                self.user['auth_token'])},
            content_type='application/json'
        )
        self.assertStatus(response, 400)
        self.assertEqual(response.json["error"], "Recording MSID missing.")

    def test_delete_listen_invalid_keys(self):
        delete_listen_url = self.custom_url_for('api_v1.delete_listen')

        # send request with invalid listened_at
        data = {
            "listened_at": "invalid listened_at",
            "recording_msid": "2cfad207-3f55-4aec-8120-86cf66e34d59"
        }

        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            headers={'Authorization': 'Token {}'.format(
                self.user['auth_token'])},
            content_type='application/json'
        )
        self.assertStatus(response, 400)
        self.assertEqual(
            response.json["error"], "invalid listened_at: Listen timestamp invalid.")

        # send request with invalid recording_msid
        data = {
            "listened_at": 1486449409,
            "recording_msid": "invalid recording_msid"
        }

        response = self.client.post(
            delete_listen_url,
            data=json.dumps(data),
            headers={'Authorization': 'Token {}'.format(
                self.user['auth_token'])},
            content_type='application/json'
        )
        self.assertEqual(
            response.json["error"], "invalid recording_msid: Recording MSID format invalid.")

    def test_delete_listen_null_body(self):
        """ Test the POST /1/delete-listen returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("api_v1.delete_listen"),
            data="null",
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_followers_returns_the_followers_of_a_user(self):
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert200(r)

        r = self.client.get(
            self.custom_url_for("social_api_v1.get_followers", user_name=self.followed_user["musicbrainz_id"]))
        self.assert200(r)
        self.assertListEqual([self.user["musicbrainz_id"]], r.json['followers'])

    def test_following_returns_the_people_who_follow_the_user(self):
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert200(r)

        r = self.client.get(self.custom_url_for("social_api_v1.get_following", user_name=self.user["musicbrainz_id"]))
        self.assert200(r)
        self.assertListEqual(['followed_user'], r.json['following'])

    def test_follow_user(self):
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert200(r)
        self.assertTrue(db_user_relationship.is_following_user(self.db_conn, self.user["id"], self.followed_user['id']))

    def test_follow_user_requires_login(self):
        r = self.client.post(self.follow_user_url)
        self.assert401(r)

    def test_following_a_nonexistent_user_errors_out(self):
        r = self.client.post(self.custom_url_for("social_api_v1.follow_user", user_name="user_doesnt_exist_lol"),
                             headers=self.follow_user_headers)
        self.assert404(r)

    def test_following_yourself_errors_out(self):
        r = self.client.post(self.custom_url_for("social_api_v1.follow_user", user_name=self.user["musicbrainz_id"]),
                             headers=self.follow_user_headers)
        self.assert400(r)

    def test_follow_user_twice_leads_to_error(self):
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert200(r)
        self.assertTrue(db_user_relationship.is_following_user(self.db_conn, self.user["id"], self.followed_user['id']))

        # now, try to follow again, this time expecting a 400
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert400(r)

    def test_unfollow_user(self):
        # first, follow the user
        r = self.client.post(self.follow_user_url, headers=self.follow_user_headers)
        self.assert200(r)
        self.assertTrue(db_user_relationship.is_following_user(self.db_conn, self.user["id"], self.followed_user['id']))

        # now, unfollow and check the db
        r = self.client.post(
            self.custom_url_for("social_api_v1.unfollow_user", user_name=self.followed_user["musicbrainz_id"]),
            headers=self.follow_user_headers
        )
        self.assert200(r)
        self.assertFalse(
            db_user_relationship.is_following_user(
                self.db_conn,
                self.user["id"],
                self.followed_user['id']
            )
        )

    def test_unfollow_not_following_user(self):
        r = self.client.post(
            self.custom_url_for("social_api_v1.unfollow_user", user_name=self.followed_user["musicbrainz_id"]),
            headers=self.follow_user_headers)
        self.assert200(r)
        self.assertFalse(
            db_user_relationship.is_following_user(
                self.db_conn,
                self.user["id"],
                self.followed_user['id']
            )
        )

    def test_unfollow_user_requires_login(self):
        r = self.client.post(
            self.custom_url_for("social_api_v1.unfollow_user", user_name=self.followed_user["musicbrainz_id"]))
        self.assert401(r)

    def test_get_user_services(self):
        db_oauth.save_token(
            self.db_conn,
            user_id=self.user['id'],
            service=ExternalServiceType.SPOTIFY,
            access_token='token',
            refresh_token='refresh_token',
            token_expires_ts=int(time.time()),
            record_listens=True,
            scopes=['user-read-recently-played']
        )
        response = self.client.get(
            self.custom_url_for("api_v1.get_service_details", user_name=self.user["musicbrainz_id"]),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(
            {"services": ["spotify"], "user_name": self.user["musicbrainz_id"]},
            response.json
        )

        response = self.client.get(
            self.custom_url_for("api_v1.get_service_details", user_name=self.user["musicbrainz_id"]),
            content_type="application/json"
        )
        self.assert401(response)

        response = self.client.get(
            self.custom_url_for("api_v1.get_service_details", user_name=self.followed_user["musicbrainz_id"]),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json"
        )
        self.assert403(response)

    def test_user_recommendations(self):
        r = self.client.get(
            self.custom_url_for("api_v1.user_recommendations", playlist_user_name=self.followed_user["musicbrainz_id"]))
        self.assert200(r)

        r = self.client.get(self.custom_url_for("api_v1.user_recommendations", playlist_user_name="does not exist"))
        self.assert404(r)

    def test_lb_radio_artist(self):
        self.insert_lb_radio_data()
        r = self.client.get(self.custom_url_for("api_v1.get_artist_radio_recordings",
                                                seed_artist_mbid="8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11",
                                                mode="easy",
                                                max_similar_artists=2,
                                                max_recordings_per_artist=2,
                                                pop_begin=0,
                                                pop_end=100),
                            content_type="application/json")
        self.assert200(r)
        keys = list(r.json.keys())
        self.assertGreater(len(keys), 0)
        self.assertEqual(len(r.json[keys[0]][0]), 4)

    def test_metadata_recording_post_null_body(self):
        """ Test that POST /1/metadata/recording/ returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("metadata.metadata_recording_post"),
            data=json.dumps(None),
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_metadata_recording_post_invalid_body(self):
        """ Test that POST /1/metadata/recording/ returns 400 for non-object, malformed, or empty bodies. """
        invalid_bodies = (
            ("[1]", "Request body must be a JSON object."),
            ("{", "Invalid JSON document submitted."),
            ("", "Invalid JSON document submitted."),
        )
        for body, expected_error in invalid_bodies:
            with self.subTest(body=body):
                response = self.client.post(
                    self.custom_url_for("metadata.metadata_recording_post"),
                    data=body,
                    content_type="application/json",
                )
                self.assert400(response)
                self.assertEqual(response.json["error"], expected_error)

    def test_metadata_recording_post_null_mbids(self):
        """ Test that POST /1/metadata/recording/ returns 400 when recording_mbids is null."""
        response = self.client.post(
            self.custom_url_for("metadata.metadata_recording_post"),
            data=json.dumps({"recording_mbids": None}),
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "recording_mbids JSON element must be present and contain a list of recording_mbids",
        )

    def test_metadata_lookup_post_null_body(self):
        """ Test that POST /1/metadata/lookup/ returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("metadata.get_mbid_mapping_post"),
            data=json.dumps(None),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_metadata_lookup_post_invalid_recordings(self):
        """ Test that POST /1/metadata/lookup/ returns 400 when recordings has the wrong shape. """
        invalid_recordings = (
            {"a": 1},
            [None],
            [{"artist_name": 1, "recording_name": "x"}],
            [{"artist_name": "x", "recording_name": 1}],
            [{"artist_name": "x", "recording_name": "y", "release_name": 1}],
        )
        for recordings in invalid_recordings:
            with self.subTest(recordings=recordings):
                response = self.client.post(
                    self.custom_url_for("metadata.get_mbid_mapping_post"),
                    data=json.dumps({"recordings": recordings}),
                    headers={"Authorization": f"Token {self.user['auth_token']}"},
                    content_type="application/json",
                )
                self.assert400(response)

    def test_submit_manual_mapping_null_body(self):
        """ Test that POST /1/metadata/submit_manual_mapping/ returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("metadata.submit_manual_mapping"),
            data=json.dumps(None),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_make_acrr_input_null_release_name(self):
        """ Test that make_acrr_input returns None when release_name is None or empty. """
        recording = {
            "artist_name": "Arijit Singh",
            "recording_name": "Tum Hi Ho",
            "release_name": None,
        }
        self.assertIsNone(make_acrr_input(recording))
        recording["release_name"] = ""
        self.assertIsNone(make_acrr_input(recording))
        recording["release_name"] = "Aashiqui 2"
        self.assertIsNotNone(make_acrr_input(recording))


class ListenAPICachingTestCase(ListenAPIIntegrationTestCase):

    def wait_for_writer(self):
        # The writer updates recent listens after committing the insert and invalidating caches.
        # Polling the API before then can cache an empty result after that invalidation.
        for _ in range(20):
            if any(listen.user_id == self.user["id"]
                   and listen.ts_since_epoch == self.test_listen["listened_at"]
                   for listen in redis_connection._redis.get_recent_listens()):
                return
            time.sleep(0.5)
        self.fail("The writer did not finish processing the cache test listen within 10 seconds")

    def setUp(self):
        super(ListenAPICachingTestCase, self).setUp()
        patcher = patch.object(
            listenstore_connection.store,
            "fetch_listens",
            wraps=listenstore_connection.store.fetch_listens
        )
        self.mock_fetch_listens = patcher.start()
        self.addCleanup(patcher.stop)
        self.test_listen = {
            'listened_at': int(time.time()),
            'track_metadata': {
                'artist_name': 'Cache Test Artist',
                'track_name': 'Cache Test Track',
            }
        }

    def test_get_listens_caching_submission(self):
        """Test that listens are properly cached and invalidated"""
        url = self.custom_url_for(
            "api_v1.get_listens",
            user_name=self.user["musicbrainz_id"]
        )
        response = self.client.get(url)
        self.assert200(response)
        self.assertEqual(response.json["payload"]["listens"], [])

        self.mock_fetch_listens.assert_called_once()

        user_cache_key = f"user_listens_cache:{self.user['id']}"
        listens_key = _get_listens_cache_key(self.user["id"], count=DEFAULT_ITEMS_PER_GET)
        self.assertEqual(cache.smembers(user_cache_key), {listens_key})
        self.assertEqual(
            json.loads(cache.get(listens_key)),
            {"count": 0, "listens": [], "latest_listen_ts": 0, "oldest_listen_ts": 0}
        )

        self.mock_fetch_listens.reset_mock()
        
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps({'listen_type': 'single', 'payload': [self.test_listen]}),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type='application/json'
        )
        self.assert200(response)

        self.wait_for_writer()

        self.assertEqual(cache.smembers(user_cache_key), set())
        self.assertEqual(cache.get(listens_key), None)

        response = self.wait_for_query_to_have_items(url, num_items=1)
        data = response.json["payload"]
        cache_keys = cache.smembers(user_cache_key)
        self.assertEqual(len(cache_keys), 1)
        cached_data = json.loads(cache.get(cache_keys.pop()))

        self.assertEqual(data["count"], cached_data["count"])
        self.assertEqual(data["listens"], cached_data["listens"])
        self.assertEqual(data["latest_listen_ts"], cached_data["latest_listen_ts"])
        self.assertEqual(data["oldest_listen_ts"], cached_data["oldest_listen_ts"])
        self.mock_fetch_listens.assert_called_once()

        self.mock_fetch_listens.reset_mock()
        response = self.wait_for_query_to_have_items(url, num_items=1)
        self.assert200(response)
        self.mock_fetch_listens.assert_not_called()

        url2 = self.custom_url_for(
            "api_v1.get_listens",
            user_name=self.user["musicbrainz_id"],
            count=2
        )
        response2 = self.wait_for_query_to_have_items(url2, num_items=1)
        self.assert200(response2)
        self.assertEqual(response.json, response2.json)
        self.mock_fetch_listens.assert_called_once()
        cache_keys = cache.smembers(user_cache_key)
        self.assertEqual(len(cache_keys), 2)

    def test_get_listens_caching_deletion(self):
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps({'listen_type': 'single', 'payload': [self.test_listen]}),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type='application/json'
        )
        self.assert200(response)
        self.wait_for_writer()

        url = self.custom_url_for('api_v1.get_listens', user_name=self.user["musicbrainz_id"])
        response = self.wait_for_query_to_have_items(url, num_items=1)
        self.assert200(response)

        user_cache_key = f"user_listens_cache:{self.user['id']}"
        listens_key = _get_listens_cache_key(self.user["id"], count=DEFAULT_ITEMS_PER_GET)
        self.assertEqual(cache.smembers(user_cache_key), {listens_key})

        listen = response.json['payload']['listens'][0]
        delete_response = self.client.post(
            self.custom_url_for('api_v1.delete_listen'),
            data=json.dumps({
                'listened_at': listen['listened_at'],
                'recording_msid': listen['recording_msid']
            }),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type='application/json'
        )
        self.assert200(delete_response)

        self.assertEqual(cache.smembers(user_cache_key), set())
        self.assertEqual(cache.get(listens_key), None)

        delete_listens()
        with listens_db.engine.connect() as connection:
            self.assertEqual(connection.execute(text(
                "SELECT count(*) FROM listen WHERE user_id = :user_id"
            ), {"user_id": self.user["id"]}).scalar(), 0)
            self.assertEqual(connection.execute(text(
                "SELECT status FROM listen_delete_metadata WHERE user_id = :user_id"
            ), {"user_id": self.user["id"]}).scalar(), "complete")
        self.mock_fetch_listens.reset_mock()
        response = self.client.get(url)
        self.assert200(response)
        # Cache invalidation forces a fresh fetch from the listens DB, where the listen is deleted.
        self.mock_fetch_listens.assert_called_once()
        self.assertEqual(response.json["payload"]["listens"], [])

    def test_get_listens_caching_manual_mapping(self):
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps({'listen_type': 'single', 'payload': [self.test_listen]}),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type='application/json'
        )
        self.assert200(response)
        self.wait_for_writer()

        url = self.custom_url_for('api_v1.get_listens', user_name=self.user["musicbrainz_id"])
        response = self.wait_for_query_to_have_items(url, num_items=1)
        self.assert200(response)

        user_cache_key = f"user_listens_cache:{self.user['id']}"
        listens_key = _get_listens_cache_key(self.user["id"], count=DEFAULT_ITEMS_PER_GET)
        self.assertEqual(cache.smembers(user_cache_key), {listens_key})

        recording_mbid = str(uuid.uuid4())
        response = self.client.post(
            self.custom_url_for("metadata.submit_manual_mapping"),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            json={
                "recording_msid": response.json["payload"]["listens"][0]["recording_msid"],
                "recording_mbid": recording_mbid,
            },
        )
        self.assert200(response)

        self.assertEqual(cache.smembers(user_cache_key), set())
        self.assertEqual(cache.get(listens_key), None)

        response = self.client.get(url)
        self.assert200(response)
        self.assertEqual(
            response.json["payload"]["listens"][0]["track_metadata"]["mbid_mapping"]["recording_mbid"],
            recording_mbid
        )
