import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from werkzeug.exceptions import BadRequest

from listenbrainz.websockets.websockets import joined


class WebSocketsJoinedTestCase(unittest.TestCase):

    def test_missing_playlist_id_raises_bad_request(self):
        for payload in ({}, "not-a-dict"):
            with self.subTest(payload=payload):
                with self.assertRaises(BadRequest):
                    joined(payload)

    def test_invalid_playlist_uuid_raises_bad_request(self):
        with patch("listenbrainz.websockets.websockets.db_playlist.get_by_mbid") as get_by_mbid:
            with self.assertRaises(BadRequest):
                joined({"playlist_id": "not-a-valid-uuid"})
            get_by_mbid.assert_not_called()

    def test_unauthenticated_user_disconnects_without_db_lookup(self):
        playlist_id = "00000000-0000-0000-0000-000000000001"
        anon_user = SimpleNamespace(is_authenticated=False)
        with patch("listenbrainz.websockets.websockets.current_user", anon_user), \
             patch("listenbrainz.websockets.websockets.db_playlist.get_by_mbid") as get_by_mbid, \
             patch("listenbrainz.websockets.websockets.disconnect") as disconnect:
            joined({"playlist_id": playlist_id})
            get_by_mbid.assert_not_called()
            disconnect.assert_called_once_with()

    def test_nonexistent_playlist_disconnects_without_attribute_error(self):
        playlist_id = "00000000-0000-0000-0000-000000000001"
        authed_user = SimpleNamespace(is_authenticated=True, id=42)
        with patch("listenbrainz.websockets.websockets.current_user", authed_user), \
             patch("listenbrainz.websockets.websockets.db_playlist.get_by_mbid", return_value=None) as get_by_mbid, \
             patch("listenbrainz.websockets.websockets.join_room") as join_room, \
             patch("listenbrainz.websockets.websockets.emit") as emit, \
             patch("listenbrainz.websockets.websockets.disconnect") as disconnect:
            joined({"playlist_id": playlist_id})
            get_by_mbid.assert_called_once()
            join_room.assert_not_called()
            emit.assert_not_called()
            disconnect.assert_called_once_with()

    def test_unauthorized_user_disconnects(self):
        playlist_id = "00000000-0000-0000-0000-000000000001"
        authed_user = SimpleNamespace(is_authenticated=True, id=42)
        playlist = Mock()
        playlist.is_modifiable_by.return_value = False
        with patch("listenbrainz.websockets.websockets.current_user", authed_user), \
             patch("listenbrainz.websockets.websockets.db_playlist.get_by_mbid", return_value=playlist), \
             patch("listenbrainz.websockets.websockets.join_room") as join_room, \
             patch("listenbrainz.websockets.websockets.emit") as emit, \
             patch("listenbrainz.websockets.websockets.disconnect") as disconnect:
            joined({"playlist_id": playlist_id})
            playlist.is_modifiable_by.assert_called_once_with(42)
            join_room.assert_not_called()
            emit.assert_not_called()
            disconnect.assert_called_once_with()

    def test_authorized_user_joins_room_and_emits(self):
        playlist_id = "00000000-0000-0000-0000-000000000001"
        authed_user = SimpleNamespace(is_authenticated=True, id=42)
        playlist = Mock()
        playlist.is_modifiable_by.return_value = True
        with patch("listenbrainz.websockets.websockets.current_user", authed_user), \
             patch("listenbrainz.websockets.websockets.db_playlist.get_by_mbid", return_value=playlist), \
             patch("listenbrainz.websockets.websockets.join_room") as join_room, \
             patch("listenbrainz.websockets.websockets.emit") as emit, \
             patch("listenbrainz.websockets.websockets.disconnect") as disconnect:
            joined({"playlist_id": playlist_id})
            playlist.is_modifiable_by.assert_called_once_with(42)
            join_room.assert_called_once_with(playlist_id)
            emit.assert_called_once_with("joined", {"status": "success"}, to=playlist_id)
            disconnect.assert_not_called()
