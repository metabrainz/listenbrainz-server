from unittest.mock import patch

from psycopg2.extras import execute_values
from psycopg2.sql import SQL, Identifier

from listenbrainz.tests.integration import ListenAPIIntegrationTestCase

ARTIST_MBID = "11111111-1111-1111-1111-111111111111"
BOTH_MBID = "22222222-2222-2222-2222-222222222222"
MLHD_ONLY_MBID = "33333333-3333-3333-3333-333333333333"
LB_ONLY_MBID = "44444444-4444-4444-4444-444444444444"
MISSING_MBID = "55555555-5555-5555-5555-555555555555"
RELEASE_MBID = "66666666-6666-6666-6666-666666666666"

COUNT_ENTITIES = ("recording", "artist", "release", "release_group")
TOP_ENTITIES = ("recording", "release_group")


class PopularityAPITestCase(ListenAPIIntegrationTestCase):

    def setUp(self):
        super().setUp()
        self.auth_headers = {"Authorization": f"Token {self.user['auth_token']}"}
        self._created_tables = []

        with self.listens_conn.connection.cursor() as curs:
            for entity in COUNT_ENTITIES:
                mbid_col = f"{entity}_mbid"
                for prefix, rows in (
                    ("", [(BOTH_MBID, 10, 2), (LB_ONLY_MBID, 7, 3)]),
                    ("mlhd_", [(BOTH_MBID, 100, 20), (MLHD_ONLY_MBID, 50, 5)]),
                ):
                    table_name = f"{prefix}{entity}"
                    self._created_tables.append(table_name)
                    curs.execute(
                        SQL("DROP TABLE IF EXISTS {table}").format(
                            table=Identifier("popularity", table_name)
                        )
                    )
                    curs.execute(
                        SQL(
                            "CREATE TABLE {table} ({mbid_col} UUID NOT NULL, "
                            "total_listen_count INTEGER NOT NULL, total_user_count INTEGER NOT NULL)"
                        ).format(
                            table=Identifier("popularity", table_name),
                            mbid_col=Identifier(mbid_col),
                        )
                    )
                    execute_values(
                        curs,
                        SQL(
                            "INSERT INTO {table} ({mbid_col}, total_listen_count, total_user_count) VALUES %s"
                        ).format(
                            table=Identifier("popularity", table_name),
                            mbid_col=Identifier(mbid_col),
                        ),
                        rows,
                    )

            for entity in TOP_ENTITIES:
                mbid_col = f"{entity}_mbid"
                for prefix, rows in (
                    (
                        "top_",
                        [
                            (ARTIST_MBID, BOTH_MBID, 10, 2),
                            (ARTIST_MBID, LB_ONLY_MBID, 25, 4),
                        ],
                    ),
                    (
                        "mlhd_top_",
                        [
                            (ARTIST_MBID, BOTH_MBID, 100, 20),
                            (ARTIST_MBID, MLHD_ONLY_MBID, 50, 5),
                        ],
                    ),
                ):
                    table_name = f"{prefix}{entity}"
                    self._created_tables.append(table_name)
                    curs.execute(
                        SQL("DROP TABLE IF EXISTS {table}").format(
                            table=Identifier("popularity", table_name)
                        )
                    )
                    curs.execute(
                        SQL(
                            "CREATE TABLE {table} (artist_mbid UUID NOT NULL, {mbid_col} UUID NOT NULL, "
                            "total_listen_count INTEGER NOT NULL, total_user_count INTEGER NOT NULL)"
                        ).format(
                            table=Identifier("popularity", table_name),
                            mbid_col=Identifier(mbid_col),
                        )
                    )
                    execute_values(
                        curs,
                        SQL(
                            "INSERT INTO {table} (artist_mbid, {mbid_col}, total_listen_count, total_user_count) VALUES %s"
                        ).format(
                            table=Identifier("popularity", table_name),
                            mbid_col=Identifier(mbid_col),
                        ),
                        rows,
                    )

        self.listens_conn.connection.commit()

    def tearDown(self):
        with self.listens_conn.connection.cursor() as curs:
            for table_name in self._created_tables:
                curs.execute(
                    SQL("DROP TABLE IF EXISTS {table}").format(
                        table=Identifier("popularity", table_name)
                    )
                )
        self.listens_conn.connection.commit()
        super().tearDown()

    def test_post_popularity_counts_mlhd_param(self):
        mbids = [BOTH_MBID, MLHD_ONLY_MBID, LB_ONLY_MBID, MISSING_MBID]

        for entity in COUNT_ENTITIES:
            with self.subTest(entity=entity):
                mbid_key = f"{entity}_mbid"
                url = self.custom_url_for(f"popularity_api_v1.popularity_{entity}")
                payload = {f"{mbid_key}s": mbids}

                expected_combined = [
                    {mbid_key: BOTH_MBID, "total_listen_count": 110, "total_user_count": 22},
                    {mbid_key: MLHD_ONLY_MBID, "total_listen_count": 50, "total_user_count": 5},
                    {mbid_key: LB_ONLY_MBID, "total_listen_count": 7, "total_user_count": 3},
                    {mbid_key: MISSING_MBID, "total_listen_count": None, "total_user_count": None},
                ]
                expected_lb_only = [
                    {mbid_key: BOTH_MBID, "total_listen_count": 10, "total_user_count": 2},
                    {mbid_key: MLHD_ONLY_MBID, "total_listen_count": None, "total_user_count": None},
                    {mbid_key: LB_ONLY_MBID, "total_listen_count": 7, "total_user_count": 3},
                    {mbid_key: MISSING_MBID, "total_listen_count": None, "total_user_count": None},
                ]

                resp = self.client.post(url, json=payload)
                self.assert200(resp)
                self.assertEqual(resp.json, expected_combined)

                resp = self.client.post(url, json=payload, query_string={"mlhd": "true"})
                self.assert200(resp)
                self.assertEqual(resp.json, expected_combined)

                resp = self.client.post(url, json=payload, query_string={"mlhd": "false"})
                self.assert200(resp)
                self.assertEqual(resp.json, expected_lb_only)

                resp = self.client.post(url, json=payload, query_string={"mlhd": "FALSE"})
                self.assert200(resp)
                self.assertEqual(resp.json, expected_lb_only)

                resp = self.client.post(url, json=payload, query_string={"mlhd": "invalid"})
                self.assert400(resp)

    def test_post_popularity_empty_mlhd_param_uses_default(self):
        url = self.custom_url_for("popularity_api_v1.popularity_recording")
        resp = self.client.post(
            url,
            json={"recording_mbids": [BOTH_MBID]},
            query_string={"mlhd": ""},
        )
        self.assert200(resp)
        self.assertEqual(
            resp.json,
            [{"recording_mbid": BOTH_MBID, "total_listen_count": 110, "total_user_count": 22}],
        )

    @patch("listenbrainz.db.popularity.color.fetch_color_for_releases", return_value={})
    @patch("listenbrainz.db.popularity.load_recordings_from_mbids_with_redirects")
    @patch("listenbrainz.db.popularity.psycopg2")
    def test_top_recordings_for_artist_mlhd_param(self, mock_psycopg2, mock_load, mock_color):
        mock_load.side_effect = lambda mb_curs, listens_curs, mbids: [
            {
                "recording_mbid": mbid,
                "release_mbid": RELEASE_MBID,
                "artist_credit_name": "Test Artist",
                "artist_credit_mbids": [ARTIST_MBID],
            }
            for mbid in mbids
        ]
        url = self.custom_url_for("popularity_api_v1.top_recordings_for_artist", artist_mbid=ARTIST_MBID)
        expected_combined = [
            (BOTH_MBID, 110, 22),
            (MLHD_ONLY_MBID, 50, 5),
            (LB_ONLY_MBID, 25, 4),
        ]
        expected_lb_only = [
            (LB_ONLY_MBID, 25, 4),
            (BOTH_MBID, 10, 2),
        ]

        with patch.dict(self.app.config, {"MB_DATABASE_URI": "mock"}):
            # Default (populates combined cache)
            resp = self.client.get(url, headers=self.auth_headers)
            self.assert200(resp)
            self.assertEqual(
                [(r["recording_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
                expected_combined,
            )

            # LB-only with warm combined cache (must not hit default cache)
            resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "false"})
            self.assert200(resp)
            self.assertEqual(
                [(r["recording_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
                expected_lb_only,
            )

            # Default again (must not be poisoned by LB-only cache)
            resp = self.client.get(url, headers=self.auth_headers)
            self.assert200(resp)
            self.assertEqual(
                [(r["recording_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
                expected_combined,
            )

            resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "true"})
            self.assert200(resp)
            self.assertEqual(
                [(r["recording_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
                expected_combined,
            )

    def test_top_recordings_for_artist_invalid_mlhd_returns_400(self):
        url = self.custom_url_for("popularity_api_v1.top_recordings_for_artist", artist_mbid=ARTIST_MBID)
        resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "invalid"})
        self.assert400(resp)

    @patch("listenbrainz.db.popularity.color.fetch_color_for_releases", return_value={})
    @patch("listenbrainz.db.popularity.fetch_release_group_metadata")
    def test_top_release_groups_for_artist_mlhd_param(self, mock_fetch_rg, mock_color):
        mock_fetch_rg.side_effect = lambda mbids, incs=None: {
            mbid: {"release": {"caa_release_mbid": RELEASE_MBID}}
            for mbid in mbids
        }
        url = self.custom_url_for("popularity_api_v1.top_release_groups_for_artist", artist_mbid=ARTIST_MBID)
        expected_combined = [
            (BOTH_MBID, 110, 22),
            (MLHD_ONLY_MBID, 50, 5),
            (LB_ONLY_MBID, 25, 4),
        ]
        expected_lb_only = [
            (LB_ONLY_MBID, 25, 4),
            (BOTH_MBID, 10, 2),
        ]

        # Default (populates combined cache)
        resp = self.client.get(url, headers=self.auth_headers)
        self.assert200(resp)
        self.assertEqual(
            [(r["release_group_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
            expected_combined,
        )

        # LB-only with warm combined cache (must not hit default cache)
        resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "false"})
        self.assert200(resp)
        self.assertEqual(
            [(r["release_group_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
            expected_lb_only,
        )

        # Default again (must not be poisoned by LB-only cache)
        resp = self.client.get(url, headers=self.auth_headers)
        self.assert200(resp)
        self.assertEqual(
            [(r["release_group_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
            expected_combined,
        )

        resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "true"})
        self.assert200(resp)
        self.assertEqual(
            [(r["release_group_mbid"], r["total_listen_count"], r["total_user_count"]) for r in resp.json],
            expected_combined,
        )

    def test_top_release_groups_for_artist_invalid_mlhd_returns_400(self):
        url = self.custom_url_for("popularity_api_v1.top_release_groups_for_artist", artist_mbid=ARTIST_MBID)
        resp = self.client.get(url, headers=self.auth_headers, query_string={"mlhd": "invalid"})
        self.assert400(resp)
