import unittest

from listenbrainz.domain.service_urls import (
    normalize_service_url,
    service_api_url,
)


class ServiceURLsTestCase(unittest.TestCase):
    def test_valid_bases_and_installation_paths(self):
        for base, expected in (
            ("https://music.example/", "https://music.example"),
            ("https://music.example/music/", "https://music.example/music"),
            ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
            ("http://[::1]:8080/music", "http://[::1]:8080/music"),
            ("https://music.example/my%20music", "https://music.example/my%20music"),
        ):
            with self.subTest(base=base):
                self.assertEqual(normalize_service_url(base), expected)
                self.assertEqual(service_api_url(base, "/rest/ping"), expected + "/rest/ping")

    def test_invalid_bases(self):
        for base in (
            None, 42, ["https://music.example"], "", "music.example", "ftp://music.example",
            "https:///music", "https://user:password@music.example", "https://@music.example",
            "https://music.example?", "https://music.example?x=1",
            "https://music.example#", "https://music.example#fragment",
            "https://music.example:invalid", "https://music.example:65536",
            "https://music.example:0", "https://music.example:", "https://[::1",
            "https://[::1]extra", "https://[::1]:80extra",
            "https://music.example\n", " https://music.example", "https://music.example/\tpath",
            "https://music.example\\path", "https://music%2eexample",
        ):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    normalize_service_url(base)
