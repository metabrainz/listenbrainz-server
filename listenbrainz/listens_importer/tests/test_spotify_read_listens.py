import os
import json
import time

import listenbrainz.webserver
from datetime import datetime, timedelta, timezone

import listenbrainz.db.user as db_user
from data.model.external_service import ExternalServiceType
from listenbrainz.domain.external_service import ExternalServiceAPIError, ExternalServiceError, \
    ExternalServiceInvalidGrantError
from listenbrainz.domain.spotify import SpotifyService, SPOTIFY_INVALID_GRANT_ERROR_MESSAGE
from listenbrainz.listens_importer.spotify import SpotifyImporter, SPOTIFY_LAST_LISTEN_CACHE_KEY
from listenbrainz.webserver.views.api_tools import LISTEN_TYPE_PLAYING_NOW
from unittest.mock import patch
from listenbrainz.db.testing import DatabaseTestCase
from listenbrainz.db import external_service_oauth as db_oauth, listens_importer as db_import


class ConvertListensTestCase(DatabaseTestCase):

    def setUp(self):
        super(ConvertListensTestCase, self).setUp()
        self.user = db_user.get_or_create(self.db_conn, 1, 'testuserpleaseignore')

        self.DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')
        db_oauth.save_token(self.db_conn, user_id=self.user['id'], service=ExternalServiceType.SPOTIFY,
                            access_token='token', refresh_token='refresh',
                            token_expires_ts=int(time.time()) + 1000, record_listens=True,
                            scopes=['user-read-recently-played'])

    def tearDown(self):
        try:
            from brainzutils import cache
            cache.delete(SPOTIFY_LAST_LISTEN_CACHE_KEY % self.user['id'])
        except Exception:
            pass
        super().tearDown()

    @staticmethod
    def _make_spotify_play(
        played_at_ts: int,
        track_id: str = "track1",
        name: str = "Song",
        artist: str = "Artist",
        duration_ms: int = 240000,
    ) -> dict:
        played_at = datetime.fromtimestamp(played_at_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "played_at": played_at,
            "track": {
                "name": name,
                "artists": [
                    {"name": artist, "external_urls": {"spotify": f"https://open.spotify.com/artist/{artist}"}}
                ],
                "album": {
                    "name": "Album",
                    "artists": [
                        {"name": artist, "external_urls": {"spotify": f"https://open.spotify.com/artist/{artist}"}}
                    ],
                },
                "track_number": 1,
                "disc_number": 1,
                "duration_ms": duration_ms,
                "external_urls": {"spotify": f"https://open.spotify.com/track/{track_id}"},
            },
        }

    def test_parse_play_to_listen_no_isrc(self):
        data = json.load(open(os.path.join(self.DATA_DIR, 'spotify_play_no_isrc.json')))

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            listen = importer.convert_spotify_recent_play_to_listen(data)[0]

        expected_listen = {
            'listened_at': 1519241031.761,
            'track_metadata': {
                'artist_name': 'The Hollies',
                'track_name': "Draggin' My Heels - Special Disco Version",
                'release_name': 'Down To The Sea And Back: The Continuing Journey Of The Balearic Beat. Volume 1.',
                'additional_info': {
                    'tracknumber': 10,
                    'discnumber': 1,
                    'spotify_artist_ids': ['https://open.spotify.com/artist/6waa8mKu91GjzD4NlONlNJ'],
                    'artist_names': ['The Hollies'],
                    'duration_ms': 392080,
                    'spotify_album_id': 'https://open.spotify.com/album/2XoKFlFYe5Cy2Zt8gSHsWH',
                    'release_artist_name': 'The San Sebastian Strings',
                    'release_artist_names': ['The San Sebastian Strings'],
                    'spotify_album_artist_ids': ['https://open.spotify.com/artist/5SPV5qSO1UNNwwBCzrNfum'],
                    'spotify_id': 'https://open.spotify.com/track/5SvAa2E5qyvZzfFlVtnXsQ',
                    'origin_url': 'https://open.spotify.com/track/5SvAa2E5qyvZzfFlVtnXsQ',
                    'submission_client': 'listenbrainz',
                    'music_service': 'spotify.com'
                }
            }
        }

        self.assertDictEqual(listen, expected_listen)

    def test_parse_play_to_listen_many_artists(self):
        self.maxDiff = None

        # If a spotify play record has many artists, make sure they are appended
        data = json.load(open(os.path.join(self.DATA_DIR, 'spotify_play_two_artists.json')))

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            listen = importer.convert_spotify_recent_play_to_listen(data)[0]

        expected_listen = {
            'listened_at': 1519240503.665,
            'track_metadata': {
                'artist_name': 'Robert Plant, Alison Krauss',
                'track_name': 'Rich Woman',
                'release_name': 'Raising Sand',
                'additional_info': {
                    'tracknumber': 1,
                    'discnumber': 1,
                    'isrc': 'USRO20707501',
                    'spotify_artist_ids': ['https://open.spotify.com/artist/1OwarW4LEHnoep20ixRA0y',
                                           'https://open.spotify.com/artist/5J6L7N6B4nI1M5cwa29mQG'],
                    'artist_names': ['Robert Plant', 'Alison Krauss'],
                    'duration_ms': 243480,
                    'spotify_album_id': 'https://open.spotify.com/album/3Z5nkL4z2Tsa3b79vv6LXb',
                    'release_artist_name': 'Robert Plant, Alison Krauss',
                    'release_artist_names': ['Robert Plant', 'Alison Krauss'],
                    'spotify_album_artist_ids': ['https://open.spotify.com/artist/1OwarW4LEHnoep20ixRA0y',
                                                 'https://open.spotify.com/artist/5J6L7N6B4nI1M5cwa29mQG'],
                    'spotify_id': 'https://open.spotify.com/track/6bnmRsdxYacqLSlS36EJT6',
                    'origin_url': 'https://open.spotify.com/track/6bnmRsdxYacqLSlS36EJT6',
                    'submission_client': 'listenbrainz',
                    'music_service': 'spotify.com'
                }
            }
        }

        self.assertDictEqual(listen, expected_listen)

    @patch('listenbrainz.listens_importer.base.send_mail')
    def test_notify_user(self, mock_send_mail):
        db_user.create(self.db_conn, 2, "two", "one@two.one")
        app = listenbrainz.webserver.create_app()
        app.config['SERVER_NAME'] = "test"
        with app.app_context():
            importer = SpotifyImporter()
            importer.notify_error(musicbrainz_id="two", error='some random error')
        mock_send_mail.assert_called_once()
        self.assertListEqual(mock_send_mail.call_args[1]['recipients'], ['one@two.one'])

    @patch('listenbrainz.domain.spotify.SpotifyService.update_status')
    @patch.object(SpotifyImporter, 'notify_error')
    @patch.object(SpotifyImporter, 'make_api_request')
    def test_notification_on_api_error(self, mock_make_api_request, mock_notify_error, mock_update):
        mock_make_api_request.side_effect = ExternalServiceAPIError('api borked')
        app = listenbrainz.webserver.create_app()
        app.config['TESTING'] = False
        with app.app_context():
            importer = SpotifyImporter()
            importer.process_all_users()
            mock_notify_error.assert_called_once_with(self.user['musicbrainz_id'], 'api borked')
            mock_update.assert_called_once()

    @patch.object(SpotifyImporter, 'notify_error')
    @patch.object(SpotifyImporter, 'make_api_request')
    def test_no_notification_while_already_in_error(self, mock_make_api_request, mock_notify_error):
        db_import.update_status(self.db_conn, self.user['id'], ExternalServiceType.SPOTIFY, "Error", 0,
                                error={"message": "api borked", "retry": True})
        mock_make_api_request.side_effect = ExternalServiceAPIError('api borked')
        app = listenbrainz.webserver.create_app()
        app.config['TESTING'] = False
        with app.app_context():
            importer = SpotifyImporter()
            importer.exclude_error = False
            success, failure = importer.process_all_users()
        self.assertEqual(failure, 1)
        mock_notify_error.assert_not_called()

    @patch('listenbrainz.domain.spotify.SpotifyService.refresh_access_token')
    @patch.object(SpotifyImporter, 'notify_error')
    def test_notification_on_invalid_grant(self, mock_notify_error, mock_refresh_access_token):
        mock_refresh_access_token.side_effect = ExternalServiceInvalidGrantError
        expired_token_spotify_user = dict(
            user_id=self.user['id'],
            musicbrainz_id=self.user['musicbrainz_id'],
            musicbrainz_row_id=self.user['musicbrainz_row_id'],
            access_token='old-token',
            token_expires=datetime.now(timezone.utc) - timedelta(minutes=1),
            refresh_token='old-refresh-token',
            last_updated=None,
            latest_listened_at=None,
            scopes=['user-read-recently-played'],
            status={"count": 0},
            error=None,
        )
        app = listenbrainz.webserver.create_app()
        app.config['TESTING'] = False
        with app.app_context(), self.assertRaises(ExternalServiceError):
            importer = SpotifyImporter()
            importer.process_one_user(expired_token_spotify_user)

        mock_notify_error.assert_called_once_with(self.user['musicbrainz_id'], SPOTIFY_INVALID_GRANT_ERROR_MESSAGE)
        status = db_import.get_import_status(self.db_conn, self.user['id'], ExternalServiceType.SPOTIFY)
        self.assertEqual(SPOTIFY_INVALID_GRANT_ERROR_MESSAGE, status["error"]["message"])
        self.assertEqual("invalid_grant", status["error"]["reason"])
        self.assertFalse(status["error"]["retry"])

    @patch('spotipy.Spotify')
    def test_spotipy_methods_are_called_with_correct_params(self, mock_spotipy):
        mock_spotipy.return_value.current_user_playing_track.return_value = None

        with listenbrainz.webserver.create_app().app_context():
            SpotifyService().update_latest_listen_ts(self.user['id'],
                                                     int(datetime(2014, 5, 13, 16, 53, 20).timestamp()))
            importer = SpotifyImporter()
            importer.process_all_users()
            mock_spotipy.return_value.current_user_playing_track.assert_called_once()
            mock_spotipy.return_value.current_user_recently_played.assert_called_once_with(limit=50, after=1400000000000)

    @patch.object(SpotifyImporter, 'submit_listens_to_listenbrainz')
    @patch.object(SpotifyImporter, 'get_user_recently_played')
    @patch.object(SpotifyImporter, 'get_user_currently_playing')
    def test_paused_track_is_not_submitted_as_playing_now(self, mock_currently_playing, mock_recently_played,
                                                          mock_submit):
        with open(os.path.join(self.DATA_DIR, 'spotify_play_two_artists.json')) as f:
            track = json.load(f)['track']
        mock_recently_played.return_value = None

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()

            mock_currently_playing.return_value = {'is_playing': False, 'item': track}
            importer.process_all_users()
            mock_submit.assert_not_called()

            mock_currently_playing.return_value = {'is_playing': True, 'item': track}
            importer.process_all_users()
            mock_submit.assert_called_once()
            self.assertEqual(mock_submit.call_args[1]['listen_type'], LISTEN_TYPE_PLAYING_NOW)

    @patch('spotipy.Spotify.current_user_recently_played')
    @patch('spotipy.Spotify.current_user_playing_track')
    def test_spotipy_methods_are_called_with_correct_params_with_no_latest_listened_at(self, mock_current_user_playing_track, mock_current_user_recently_played):
        mock_current_user_playing_track.return_value = None
        mock_current_user_recently_played.return_value = None

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            importer.process_all_users()
            mock_current_user_playing_track.assert_called_once()
            mock_current_user_recently_played.assert_called_once_with(limit=50, after=0)

    @patch('listenbrainz.domain.spotify.SpotifyService.refresh_user_token')
    def process_one_user(self, mock_refresh_user_token):
        mock_refresh_user_token.side_effect = ExternalServiceInvalidGrantError
        expired_token_spotify_user = dict(
            user_id=1,
            musicbrainz_id='spotify_user',
            musicbrainz_row_id=312,
            access_token='old-token',
            token_expires=int(time.time()),
            refresh_token='old-refresh-token',
            last_updated=None,
            latest_listened_at=None,
            scopes=['user-read-recently-played'],
        )
        with (self.assertRaises(ExternalServiceInvalidGrantError),
              listenbrainz.webserver.create_app().app_context()):
            importer = SpotifyImporter()
            importer.process_one_user(expired_token_spotify_user)

    @patch.object(SpotifyImporter, 'submit_listens_to_listenbrainz')
    @patch.object(SpotifyImporter, 'get_user_recently_played')
    @patch.object(SpotifyImporter, 'get_user_currently_playing')
    def test_deduplicate_device_switch_within_batch(self, mock_currently_playing, mock_recently_played, mock_submit):
        base_ts = int(time.time()) - 1000
        mock_currently_playing.return_value = None
        mock_recently_played.return_value = {
            "items": [
                self._make_spotify_play(base_ts + 180, duration_ms=240000),
                self._make_spotify_play(base_ts + 60, duration_ms=240000),
                self._make_spotify_play(base_ts, duration_ms=240000),
            ]
        }

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            success, failure = importer.process_all_users()

        self.assertEqual((success, failure), (1, 0))
        mock_submit.assert_called_once()
        submitted_listens = mock_submit.call_args[0][1]
        self.assertEqual(len(submitted_listens), 1)
        self.assertEqual(submitted_listens[0]["listened_at"], base_ts)
        status = db_import.get_import_status(self.db_conn, self.user['id'], ExternalServiceType.SPOTIFY)
        self.assertEqual(status["latest_listened_at"], base_ts + 180)

    @patch.object(SpotifyImporter, 'submit_listens_to_listenbrainz')
    @patch.object(SpotifyImporter, 'get_user_recently_played')
    @patch.object(SpotifyImporter, 'get_user_currently_playing')
    def test_deduplicate_device_switch_across_polls(self, mock_currently_playing, mock_recently_played, mock_submit):
        base_ts = int(time.time()) - 1000
        mock_currently_playing.return_value = None
        mock_recently_played.side_effect = [
            {"items": [self._make_spotify_play(base_ts, duration_ms=240000)]},
            {"items": [self._make_spotify_play(base_ts + 120, duration_ms=240000)]},
        ]

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            self.assertEqual(importer.process_all_users(), (1, 0))
            self.assertEqual(importer.process_all_users(), (1, 0))

        mock_submit.assert_called_once()
        self.assertEqual(mock_submit.call_args[0][1][0]["listened_at"], base_ts)
        status = db_import.get_import_status(self.db_conn, self.user['id'], ExternalServiceType.SPOTIFY)
        self.assertEqual(status["latest_listened_at"], base_ts + 120)

    @patch.object(SpotifyImporter, 'submit_listens_to_listenbrainz')
    @patch.object(SpotifyImporter, 'get_user_recently_played')
    @patch.object(SpotifyImporter, 'get_user_currently_playing')
    def test_does_not_drop_legitimate_repeat_or_interleaved_track(
        self, mock_currently_playing, mock_recently_played, mock_submit
    ):
        base_ts = int(time.time()) - 1000
        mock_currently_playing.return_value = None
        mock_recently_played.return_value = {
            "items": [
                self._make_spotify_play(base_ts + 360, track_id="track1", name="Song 1", duration_ms=240000),
                self._make_spotify_play(base_ts + 300, track_id="track2", name="Song 2", duration_ms=180000),
                self._make_spotify_play(base_ts + 240, track_id="track1", name="Song 1", duration_ms=240000),
                self._make_spotify_play(base_ts, track_id="track1", name="Song 1", duration_ms=240000),
            ]
        }

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            self.assertEqual(importer.process_all_users(), (1, 0))

        mock_submit.assert_called_once()
        submitted_timestamps = [item["listened_at"] for item in mock_submit.call_args[0][1]]
        self.assertEqual(submitted_timestamps, [base_ts, base_ts + 240, base_ts + 300, base_ts + 360])

    @patch.object(SpotifyImporter, 'submit_listens_to_listenbrainz')
    @patch.object(SpotifyImporter, 'get_user_recently_played')
    @patch.object(SpotifyImporter, 'get_user_currently_playing')
    def test_failed_submission_does_not_cache_listen_for_retry(
        self, mock_currently_playing, mock_recently_played, mock_submit
    ):
        base_ts = int(time.time()) - 1000
        mock_currently_playing.return_value = None
        play = self._make_spotify_play(base_ts, duration_ms=240000)
        mock_recently_played.side_effect = [{"items": [play]}, {"items": [play]}]
        mock_submit.side_effect = [ExternalServiceError("queue down"), None]

        with listenbrainz.webserver.create_app().app_context():
            importer = SpotifyImporter()
            self.assertEqual(importer.process_all_users(), (0, 1))
            self.assertEqual(importer.process_all_users(), (1, 0))

        self.assertEqual(mock_submit.call_count, 2)
        self.assertEqual(mock_submit.call_args[0][1][0]["listened_at"], base_ts)

    def test_deduplicate_listens_skips_dedup_without_duration(self):
        base_ts = int(time.time()) - 1000
        listens = [
            {
                "listened_at": base_ts,
                "track_metadata": {"artist_name": "Artist", "track_name": "Song", "additional_info": {}},
            },
            {
                "listened_at": base_ts + 30,
                "track_metadata": {"artist_name": "Artist", "track_name": "Song", "additional_info": {}},
            },
        ]
        result, last_listen, _ = SpotifyImporter._deduplicate_listens(listens)
        self.assertEqual(len(result), 2)
        self.assertEqual(last_listen["listened_at"], base_ts + 30)

    def test_deduplicate_listens_metadata_fallback_without_spotify_id(self):
        base_ts = int(time.time()) - 1000
        listens = [
            {
                "listened_at": base_ts,
                "track_metadata": {
                    "artist_name": "Artist",
                    "track_name": "Song",
                    "additional_info": {"duration_ms": 240000},
                },
            },
            {
                "listened_at": base_ts + 90,
                "track_metadata": {
                    "artist_name": "Artist",
                    "track_name": "Song",
                    "additional_info": {"duration_ms": 240000},
                },
            },
            {
                "listened_at": base_ts + 150,
                "track_metadata": {
                    "artist_name": "Artist",
                    "track_name": "Other Song",
                    "additional_info": {"duration_ms": 180000},
                },
            },
        ]
        result, last_listen, last_duration_s = SpotifyImporter._deduplicate_listens(listens)
        self.assertEqual([item["listened_at"] for item in result], [base_ts, base_ts + 150])
        self.assertEqual(last_listen["listened_at"], base_ts + 150)
        self.assertEqual(last_duration_s, 180)
