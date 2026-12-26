import unittest

from listenbrainz.domain.external_service import ExternalServiceError
from listenbrainz.domain.funkwhale import validate_funkwhale_url


class FunkwhaleURLsTest(unittest.TestCase):
    def test_funkwhale_keeps_origin_and_local_development_policy(self):
        self.assertEqual(validate_funkwhale_url("https://music.example/path/"), "https://music.example")
        self.assertEqual(validate_funkwhale_url("http://localhost:8000/"), "http://localhost:8000")
        self.assertEqual(validate_funkwhale_url("http://127.0.0.1:8000/"), "http://127.0.0.1:8000")
        for base in (
            "http://localhost.example", "http://127.0.0.1.example", "http://music.example",
            "https://music.example?", "https://user@music.example", "https://music.example#",
        ):
            with self.subTest(base=base), self.assertRaises(ExternalServiceError):
                validate_funkwhale_url(base)
