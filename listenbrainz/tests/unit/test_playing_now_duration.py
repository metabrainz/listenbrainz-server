import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask


class PlayingNowDurationTestCase(unittest.TestCase):

    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["PLAYING_NOW_MAX_DURATION"] = 600

    def _make_listen(self, additional_info=None, release_name=None):
        track_metadata = {
            "artist_name": "Pink Floyd",
            "track_name": "Echoes",
        }
        if release_name is not None:
            track_metadata["release_name"] = release_name
        if additional_info is not None:
            track_metadata["additional_info"] = additional_info
        return {
            "user_id": 1,
            "track_metadata": track_metadata,
        }

    def test_explicit_duration_skips_metadata_lookup(self):
        from listenbrainz.webserver.views import api_tools

        listen = self._make_listen({"duration": 420, "recording_mbid": "11111111-1111-1111-1111-111111111111"})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(api_tools, "_lookup_playing_now_duration") as mock_lookup:
            mock_redis.get_playing_now.return_value = None
            result = api_tools.handle_playing_now(listen)

        self.assertEqual(result, listen)
        mock_lookup.assert_not_called()
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 420)

    def test_explicit_duration_ms_skips_metadata_lookup(self):
        from listenbrainz.webserver.views import api_tools

        listen = self._make_listen({"duration_ms": 245000})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(api_tools, "_lookup_playing_now_duration") as mock_lookup:
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_lookup.assert_not_called()
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 245)

    def test_recording_mbid_resolves_duration_from_mb_metadata(self):
        from listenbrainz.webserver.views import api_tools
        from listenbrainz.webserver.views import metadata_api

        mbid = "7b0ccd88-be61-4cbe-b33c-84326ccb07b0"
        listen = self._make_listen({"recording_mbid": mbid})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(metadata_api, "fetch_metadata", return_value={mbid: {"recording": {"length": 1412000}}}) as mock_fetch:
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_fetch.assert_called_once_with([mbid], [])
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 1412)

    def test_missing_mbid_looks_up_mbid_then_duration(self):
        from listenbrainz.webserver.views import api_tools
        from listenbrainz.webserver.views import metadata_api

        mbid = "22222222-2222-2222-2222-222222222222"
        listen = self._make_listen(additional_info={}, release_name="Meddle")
        mock_query = MagicMock()
        mock_query.fetch.return_value = [SimpleNamespace(recording_mbid=mbid)]

        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch("listenbrainz.labs_api.labs.api.artist_credit_recording_release_lookup.ArtistCreditRecordingReleaseLookupQuery", return_value=mock_query), \
             patch.object(metadata_api, "fetch_metadata", return_value={mbid: {"recording": {"length": 1412000}}}) as mock_fetch:
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_query.fetch.assert_called_once()
        mock_fetch.assert_called_once_with([mbid], [])
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 1412)

    def test_missing_mbid_shorter_duration_uses_default_max_duration(self):
        from listenbrainz.webserver.views import api_tools
        from listenbrainz.webserver.views import metadata_api

        mbid = "22222222-2222-2222-2222-222222222222"
        listen = self._make_listen(additional_info={})
        mock_query = MagicMock()
        mock_query.fetch.return_value = [SimpleNamespace(recording_mbid=mbid)]

        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch("listenbrainz.labs_api.labs.api.artist_credit_recording_lookup.ArtistCreditRecordingLookupQuery", return_value=mock_query), \
             patch.object(metadata_api, "fetch_metadata", return_value={mbid: {"recording": {"length": 321000}}}) as mock_fetch:
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_query.fetch.assert_called_once()
        mock_fetch.assert_called_once_with([mbid], [])
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 600)

    def test_explicit_mbid_shorter_duration_uses_looked_up_duration(self):
        from listenbrainz.webserver.views import api_tools
        from listenbrainz.webserver.views import metadata_api

        mbid = "55555555-5555-5555-5555-555555555555"
        listen = self._make_listen({"recording_mbid": mbid})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(metadata_api, "fetch_metadata", return_value={mbid: {"recording": {"length": 321000}}}) as mock_fetch:
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_fetch.assert_called_once_with([mbid], [])
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 321)

    def test_lookup_without_length_falls_back_to_default_max_duration(self):
        from listenbrainz.webserver.views import api_tools
        from listenbrainz.webserver.views import metadata_api

        mbid = "33333333-3333-3333-3333-333333333333"
        listen = self._make_listen({"recording_mbid": mbid})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(metadata_api, "fetch_metadata", return_value={mbid: {"recording": {"length": None}}}):
            mock_redis.get_playing_now.return_value = None
            api_tools.handle_playing_now(listen)

        mock_redis.put_playing_now.assert_called_once_with(1, listen, 600)

    def test_lookup_exception_falls_back_to_default_max_duration(self):
        from listenbrainz.webserver.views import api_tools

        listen = self._make_listen({"recording_mbid": "44444444-4444-4444-4444-444444444444"})
        with self.app.app_context(), \
             patch.object(api_tools.redis_connection, "_redis") as mock_redis, \
             patch.object(api_tools, "_lookup_playing_now_duration", side_effect=RuntimeError("db down")):
            mock_redis.get_playing_now.return_value = None
            result = api_tools.handle_playing_now(listen)

        self.assertEqual(result, listen)
        mock_redis.put_playing_now.assert_called_once_with(1, listen, 600)
