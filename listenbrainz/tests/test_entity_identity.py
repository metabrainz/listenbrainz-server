# listenbrainz-server - Server for the ListenBrainz project.
#
# Copyright (C) 2026 MetaBrainz Foundation Inc.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

import hashlib
import json
import unittest


def encode_artist_key(artist_name: str, artist_mbid: str | None) -> str:
    """Canonical encoding for artist identity."""
    payload = {
        "artist_name": artist_name.lower() if artist_name is not None else None,
        "artist_mbid": artist_mbid
    }
    canonical_json = json.dumps(payload, separators=(',', ':'), sort_keys=False)
    return hashlib.sha256(canonical_json.encode('utf-8')).hexdigest()


def encode_recording_key(
    recording_name: str,
    recording_mbid: str | None,
    artist_name: str,
    artist_credit_mbids: list[str] | None,
    release_name: str | None,
    release_mbid: str | None,
    caa_id: int | None,
    caa_release_mbid: str | None
) -> str:
    """Canonical encoding for recording identity."""
    payload = {
        "recording_name": recording_name.lower() if recording_name is not None else None,
        "recording_mbid": recording_mbid,
        "artist_name": artist_name.lower() if artist_name is not None else None,
        "artist_credit_mbids": artist_credit_mbids,
        "release_name": release_name.lower() if release_name is not None else None,
        "release_mbid": release_mbid,
        "caa_id": caa_id,
        "caa_release_mbid": caa_release_mbid
    }
    canonical_json = json.dumps(payload, separators=(',', ':'), sort_keys=False)
    return hashlib.sha256(canonical_json.encode('utf-8')).hexdigest()


class EntityIdentityEncodingTestCase(unittest.TestCase):

    def test_null_vs_empty_string_vs_literal_sentinel(self):
        """Verify that NULL, empty string, and literal sentinel '<null>' produce strictly distinct digests."""
        key_null = encode_artist_key("Radiohead", None)
        key_empty = encode_artist_key("Radiohead", "")
        key_sentinel = encode_artist_key("Radiohead", "<null>")

        self.assertNotEqual(key_null, key_empty)
        self.assertNotEqual(key_null, key_sentinel)
        self.assertNotEqual(key_empty, key_sentinel)

    def test_whitespace_preservation(self):
        """Verify that trailing/leading whitespace is not trimmed and produces distinct digests."""
        key_normal = encode_artist_key("Radiohead", "a74b1b7f-71a5-4011-9441-d0b5e4122711")
        key_trailing = encode_artist_key("Radiohead ", "a74b1b7f-71a5-4011-9441-d0b5e4122711")
        key_leading = encode_artist_key(" Radiohead", "a74b1b7f-71a5-4011-9441-d0b5e4122711")

        self.assertNotEqual(key_normal, key_trailing)
        self.assertNotEqual(key_normal, key_leading)
        self.assertNotEqual(key_trailing, key_leading)

    def test_delimiters_in_names(self):
        """Verify that strings containing delimiters '//' or quotes are handled without ambiguity."""
        key_slash = encode_artist_key("AC//DC", "mbid-1")
        key_other = encode_artist_key("AC", "DC//mbid-1")
        self.assertNotEqual(key_slash, key_other)

    def test_array_element_ordering(self):
        """Verify that array element order is preserved and distinct orders yield distinct digests."""
        key_order1 = encode_recording_key(
            "Song", "rec-1", "Artist", ["mbid-a", "mbid-b"], "Release", "rel-1", 100, "caa-1"
        )
        key_order2 = encode_recording_key(
            "Song", "rec-1", "Artist", ["mbid-b", "mbid-a"], "Release", "rel-1", 100, "caa-1"
        )
        self.assertNotEqual(key_order1, key_order2)

    def test_recording_context_differentiation(self):
        """Verify that the same track listened to across different releases produces distinct recording entities."""
        key_album = encode_recording_key(
            "Song", "rec-1", "Artist", ["mbid-a"], "Album", "rel-album", 100, "caa-1"
        )
        key_single = encode_recording_key(
            "Song", "rec-1", "Artist", ["mbid-a"], "Single", "rel-single", 200, "caa-2"
        )
        self.assertNotEqual(key_album, key_single)

    def test_digest_length_and_hex(self):
        """Verify digest is a 64-character lowercase hex string fitting in VARCHAR(64)."""
        key = encode_artist_key("Portishead", "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11")
        self.assertEqual(len(key), 64)
        int(key, 16)  # Must be valid hex
