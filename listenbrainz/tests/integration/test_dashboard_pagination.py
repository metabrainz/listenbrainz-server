from uuid import UUID

from listenbrainz.listen import Listen
from listenbrainz.listenstore.utils import delete_listens
from listenbrainz.tests.integration import ListenAPIIntegrationTestCase
from listenbrainz.webserver import listenstore_connection


class DashboardPaginationTestCase(ListenAPIIntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.profile_url = self.custom_url_for("user.profile", user_name=self.user["musicbrainz_id"])
        self.api_url = self.custom_url_for("api_v1.get_listens", user_name=self.user["musicbrainz_id"])

    def add_listens(self, timestamps):
        listens = [
            Listen(user_id=self.user["id"], user_name=self.user["musicbrainz_id"], timestamp=timestamp,
                   recording_msid=str(UUID(int=index + 1)),
                   data={"track_name": f"Recording {index}", "artist_name": "Dashboard test", "additional_info": {}})
            for index, timestamp in enumerate(timestamps)
        ]
        listenstore_connection.store.insert(listens)
        return sorted(listens, key=lambda listen: (-listen.ts_since_epoch, listen.recording_msid))

    def page(self, **params):
        response = self.client.post(self.profile_url, query_string=params)
        self.assert200(response)
        return response.json

    def adjacent(self, page, direction):
        cursor = page["pageCursors"][direction]
        self.assertIsNotNone(cursor)
        timestamp_arg = "max_ts" if direction == "older" else "min_ts"
        return self.page(**{timestamp_arg: cursor["listened_at"], "page_msid": cursor["recording_msid"]})

    def recording_ids(self, page):
        return [listen["recording_msid"] for listen in page["listens"]]

    def test_navigates_both_ways_with_several_pages_in_the_same_second(self):
        timestamp = 1450000000
        expected = self.add_listens([timestamp] * 61)
        ids = [listen.recording_msid for listen in expected]

        self.client.get(self.api_url, query_string={"count": 25})
        first = self.page()
        self.assertIsNone(first["pageCursors"]["newer"])
        second = self.adjacent(first, "older")
        last = self.adjacent(second, "older")
        self.assertIsNone(last["pageCursors"]["older"])
        self.assertEqual(self.recording_ids(first), ids[:25])
        self.assertEqual(self.recording_ids(second), ids[25:50])
        self.assertEqual(self.recording_ids(last), ids[50:])

        self.assertEqual(self.recording_ids(self.adjacent(last, "newer")), ids[25:50])
        self.assertEqual(self.recording_ids(self.adjacent(second, "newer")), ids[:25])
        self.assertEqual(self.recording_ids(self.page(min_ts=timestamp - 1)), ids[36:])

    def test_paging_crosses_ties_and_public_timestamp_bounds_remain_exclusive(self):
        timestamp = 1450000000
        expected = self.add_listens([timestamp + 1] + [timestamp] * 26 + [timestamp - 1])
        page = self.page()
        older = self.adjacent(page, "older")
        all_ids = self.recording_ids(page) + self.recording_ids(older)
        self.assertEqual(all_ids, [listen.recording_msid for listen in expected])

        older_timestamp_only = self.client.get(self.api_url, query_string={"max_ts": timestamp})
        self.assert200(older_timestamp_only)
        self.assertEqual([listen["listened_at"] for listen in older_timestamp_only.json["payload"]["listens"]],
                         [timestamp - 1])
        newer_timestamp_only = self.client.get(self.api_url, query_string={"min_ts": timestamp})
        self.assert200(newer_timestamp_only)
        self.assertEqual([listen["listened_at"] for listen in newer_timestamp_only.json["payload"]["listens"]],
                         [timestamp + 1])

        timestamp_jump = self.page(max_ts=timestamp)
        self.assertEqual(self.recording_ids(timestamp_jump), [expected[-1].recording_msid])
        self.assertIsNotNone(timestamp_jump["pageCursors"]["newer"])

    def test_invalid_dashboard_cursor_arguments(self):
        valid = str(UUID(int=1))
        for params in (
            {"page_msid": valid},
            {"page_msid": "bad", "max_ts": 1450000000},
            {"page_msid": valid, "max_ts": 1450000000, "min_ts": 1449999999},
        ):
            with self.subTest(params=params):
                self.assert400(self.client.post(self.profile_url, query_string=params))

    def test_older_page_remains_reachable_after_removing_the_cursor_row(self):
        timestamp = 1450000000
        expected = self.add_listens([timestamp] * 28)
        first = self.page()
        cursor = first["pageCursors"]["older"]
        self.assertEqual(self.recording_ids(self.adjacent(first, "older")),
                         [listen.recording_msid for listen in expected[25:]])

        response = self.client.post(self.custom_url_for("api_v1.delete_listen"), json=cursor,
                                    headers={"Authorization": f"Token {self.user['auth_token']}"})
        self.assert200(response)
        delete_listens()

        self.assertNotIn(cursor["recording_msid"], self.recording_ids(self.page()))
        self.assertEqual(self.recording_ids(self.adjacent(first, "older")),
                         [listen.recording_msid for listen in expected[25:]])
