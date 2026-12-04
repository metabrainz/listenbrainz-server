import unittest
from io import BytesIO
from unittest.mock import patch

import requests
import requests_mock
from requests.exceptions import ChunkedEncodingError

from listenbrainz.db import couchdb


class CouchDBRoutingTestCase(unittest.TestCase):
    def setUp(self):
        self.http = self.enterContext(requests_mock.Mocker())
        for name in ("_auth", "_nodes", "_database_prefix"):
            self.addCleanup(setattr, couchdb, name, getattr(couchdb, name))
        couchdb.init("user", "password", [("one", 5985), ("two", 5985)], "test_")

    def test_reads_and_writes_share_one_round_robin(self):
        self.http.get("http://one:5985/_all_dbs", json=["test_clickhouse_artists"])
        self.http.get("http://two:5985/test_clickhouse_artists/42", json={"count": 9})
        self.http.post("http://one:5985/test_clickhouse_artists/_bulk_docs", json=[{"ok": True}])
        self.http.put("http://two:5985/test_artists/LOCK", status_code=201)

        self.assertEqual(couchdb.fetch_data("clickhouse_artists", 42), {"count": 9})
        couchdb.insert_data("clickhouse_artists", [{"_id": "42"}])
        couchdb.lock_database("artists")
        self.assertEqual([r.hostname for r in self.http.request_history], ["one", "two", "one", "two"])

    def test_read_fails_over_on_connection_and_server_errors(self):
        path = "/test_artists/42"
        self.http.get("http://one:5985" + path, [{"exc": requests.ConnectTimeout}, {"json": {"count": 1}}])
        self.http.get("http://two:5985" + path, [{"json": {"count": 2}}, {"status_code": 503}])
        self.assertEqual(couchdb.fetch_exact_data("artists", "42"), {"count": 2})
        self.assertEqual(couchdb.fetch_exact_data("artists", "42"), {"count": 1})

    def test_read_surfaces_last_server_error(self):
        for host in ("one", "two"):
            self.http.get(f"http://{host}:5985/test_artists/42", status_code=503, json={"error": "unavailable"})
        with self.assertRaises(requests.HTTPError):
            couchdb.fetch_exact_data("artists", "42")

    def test_fetch_data_propagates_unauthorized_document_response(self):
        self.http.get("/_all_dbs", json=["test_artists_20261203", "test_artists_20261204"])
        self.http.get("/test_artists_20261204/42", status_code=401, json={"error": "unauthorized"})
        with self.assertRaises(requests.HTTPError) as error:
            couchdb.fetch_data("artists_", 42)
        self.assertEqual(error.exception.response.status_code, 401)

    def test_interrupted_document_read_uses_next_node(self):
        self.http.get("http://one:5985/test_artists/42", exc=ChunkedEncodingError)
        self.http.get("http://two:5985/test_artists/42", json={"count": 2})
        self.assertEqual(couchdb.fetch_exact_data("artists", "42"), {"count": 2})

    def test_missing_document_allows_looking_in_the_previous_generation(self):
        self.http.get("http://one:5985/_all_dbs", json=["test_artists_20261203", "test_artists_20261204"])
        self.http.get("http://two:5985/test_artists_20261204/42", status_code=404)
        self.http.get("http://one:5985/test_artists_20261203/42", json={"day": 3})
        self.assertEqual(couchdb.fetch_data("artists_", 42), {"day": 3})

    def test_write_with_unknown_outcome_is_not_replayed(self):
        self.http.post("http://one:5985/test_example/_bulk_docs", exc=requests.ReadTimeout)
        with self.assertRaises(requests.ReadTimeout):
            couchdb.try_insert_data("example", [{"_id": "42"}])
        self.assertEqual(len(self.http.request_history), 1)

    def test_interrupted_bulk_write_is_not_replayed(self):
        self.http.post("http://one:5985/test_artists/_bulk_docs", exc=ChunkedEncodingError)
        with self.assertRaises(ChunkedEncodingError):
            couchdb.insert_data("artists", [{"_id": "42"}])
        self.assertEqual(len(self.http.request_history), 1)

    def test_conflict_lookup_fails_over_before_retrying_the_write(self):
        writes = self.http.post("/test_artists/_bulk_docs", [
            {"json": [{"id": "42", "error": "conflict"}]},
            {"json": [{"id": "42", "ok": True}]},
        ])
        lookups = self.http.post("/test_artists/_bulk_get", [
            {"status_code": 503},
            {"json": {"results": [{"docs": [{"ok": {"_id": "42", "_rev": "1-abc"}}]}]}},
        ])

        couchdb.insert_data("artists", [{"_id": "42", "count": 9}])
        self.assertEqual([r.hostname for r in lookups.request_history], ["two", "one"])
        self.assertEqual(lookups.request_history[0].json(), lookups.request_history[1].json())
        self.assertEqual(writes.last_request.json(), {"docs": [{"_id": "42", "_rev": "1-abc", "count": 9}]})

    def test_failed_connection_before_sending_a_write_uses_next_node(self):
        self.http.put("http://one:5985/test_example", exc=requests.ConnectTimeout)
        self.http.put("http://two:5985/test_example", status_code=201)
        couchdb.create_database("example")

    def test_empty_discovery_does_not_send_requests(self):
        couchdb.init("user", "password", [], "")
        with self.assertRaises(requests.ConnectionError):
            couchdb.create_database("example")
        self.assertEqual(self.http.request_history, [])

    def register_dump_database(self):
        self.http.get("/_all_dbs", json=["test_artists"])
        self.http.get("/test_artists/LOCK", status_code=200)
        self.http.head("/test_artists/LOCK", headers={"ETag": '"1-abc"'})
        self.http.delete("/test_artists/LOCK")

    def test_dump_tries_alternate_coordinators_before_repeating(self):
        self.register_dump_database()
        info = self.http.get("/test_artists", [{"exc": requests.ReadTimeout}, {"json": {"doc_count": 1}}])
        pages = self.http.get("/test_artists/_all_docs", [
            {"status_code": 429, "headers": {"Retry-After": "10"}},
            {"exc": ChunkedEncodingError},
            {"json": {"rows": [{"doc": {"count": 9}}]}},
        ])
        dumped = BytesIO()
        with patch.object(couchdb, "sleep") as sleep, patch.object(couchdb, "monotonic", side_effect=[100, 103]):
            couchdb.dump_database("artists", dumped)
        sleep.assert_called_once_with(7)
        self.assertEqual([r.hostname for r in info.request_history], ["one", "two"])
        self.assertEqual([r.hostname for r in pages.request_history], ["two", "one", "two"])
        self.assertEqual(dumped.getvalue(), b'{"count":9}\n')

    def test_single_node_dump_stops_after_three_retries(self):
        couchdb.init("user", "password", [("one", 5985)], "test_")
        self.register_dump_database()
        self.http.get("/test_artists", json={"doc_count": 1})
        pages = self.http.get("/test_artists/_all_docs", status_code=503)
        with self.assertRaises(requests.HTTPError) as error:
            couchdb.dump_database("artists", BytesIO())
        self.assertEqual(error.exception.response.status_code, 503)
        self.assertEqual(pages.call_count, 4)
