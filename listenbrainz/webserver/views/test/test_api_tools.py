import time
import unittest

from listenbrainz.webserver.errors import APIBadRequest
from listenbrainz.webserver.views.api_tools import validate_listen, LISTEN_TYPE_SINGLE


class UnicodeNullValidationTestCase(unittest.TestCase):

    def make_listen(self, additional_info):
        return {
            "listened_at": int(time.time()),
            "track_metadata": {
                "artist_name": "Artist",
                "track_name": "Track",
                "additional_info": additional_info,
            },
        }

    def test_unicode_null_is_rejected(self):
        """ A unicode null anywhere in additional_info (values, nested lists
        and dicts, and dict keys) should be rejected. """
        bad_additional_infos = [
            {"comment": "a\x00b"},
            {"tags": ["a\x00b"]},
            {"extra": [{"x": "a\x00b"}]},
            {"extra": [["a\x00b"]]},
            {"bad\x00key": "value"},
        ]
        for additional_info in bad_additional_infos:
            with self.subTest(additional_info=additional_info):
                with self.assertRaises(APIBadRequest):
                    validate_listen(self.make_listen(additional_info), LISTEN_TYPE_SINGLE)
