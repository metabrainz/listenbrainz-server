"""Reproduction for nested unicode-null gaps in validate_listen (no services needed)."""
import time
import unittest

from listenbrainz.webserver.errors import APIBadRequest
from listenbrainz.webserver.views.api_tools import validate_listen, LISTEN_TYPE_SINGLE


def make_listen(additional_info):
    return {
        "listened_at": int(time.time()),
        "track_metadata": {
            "artist_name": "Artist",
            "track_name": "Track",
            "additional_info": additional_info,
        },
    }


class UnicodeNullValidationTestCase(unittest.TestCase):

    def test_flat_string_is_rejected(self):
        """Control: already handled today."""
        with self.assertRaises(APIBadRequest):
            validate_listen(make_listen({"comment": "a\x00b"}), LISTEN_TYPE_SINGLE)

    def test_string_in_list_is_rejected(self):
        """Control: already handled today."""
        with self.assertRaises(APIBadRequest):
            validate_listen(make_listen({"tags": ["a\x00b"]}), LISTEN_TYPE_SINGLE)

    def test_dict_inside_list_is_rejected(self):
        with self.assertRaises(APIBadRequest):
            validate_listen(make_listen({"extra": [{"x": "a\x00b"}]}), LISTEN_TYPE_SINGLE)

    def test_list_inside_list_is_rejected(self):
        with self.assertRaises(APIBadRequest):
            validate_listen(make_listen({"extra": [["a\x00b"]]}), LISTEN_TYPE_SINGLE)

    def test_null_in_dict_key_is_rejected(self):
        with self.assertRaises(APIBadRequest):
            validate_listen(make_listen({"bad\x00key": "value"}), LISTEN_TYPE_SINGLE)
