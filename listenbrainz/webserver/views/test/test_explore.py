import datetime
from unittest import mock
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import text

from listenbrainz.db import listens
from listenbrainz.db.model.fresh_releases import FreshRelease
from listenbrainz.tests.integration import IntegrationTestCase


class ExploreViewsTestCase(IntegrationTestCase):

    def test_hue_sound(self):
        resp = self.client.get(self.custom_url_for('explore.index', path="huesound"))
        self.assert200(resp)

    def test_similar_users(self):
        resp = self.client.get(self.custom_url_for('explore.index', path="similar-users"))
        self.assert200(resp)

    def test_fresh_releases(self):
        resp = self.client.get(self.custom_url_for('explore.index', path="fresh-releases"))
        self.assert200(resp)

    @patch('listenbrainz.db.fresh_releases.get_sitewide_fresh_releases', side_effect=[([], 0), ([], 0), ([], 0)])
    def test_fresh_releases_api(self, mock_fresh):
        resp = self.client.get(self.custom_url_for('explore_api_v1.get_fresh_releases'))
        self.assert200(resp)
        mock_fresh.assert_called_with(mock.ANY, datetime.date.today(), 14, 'release_date', True, True)

        resp = self.client.get(self.custom_url_for('explore_api_v1.get_fresh_releases', release_date="2022-01-01", days=5))
        self.assert200(resp)
        mock_fresh.assert_called_with(mock.ANY, datetime.date(year=2022, month=1, day=1), 5, 'release_date', True, True)

        resp = self.client.get(self.custom_url_for('explore_api_v1.get_fresh_releases', sort="artist_credit_name", past=False))
        self.assert200(resp)
        mock_fresh.assert_called_with(mock.ANY, datetime.date.today(), 14, 'artist_credit_name', False, True)

    @patch("listenbrainz.db.fresh_releases.get_sitewide_fresh_releases")
    def test_fresh_release_groups_report_album_cache_availability(self, get_releases):
        cached_group = UUID("bfbed4d8-09a1-4222-a4a9-e10c07e1be62")
        uncached_group = UUID("4f50946d-e3d1-47c4-8c46-409641042f8c")
        artist = UUID("e148e786-f078-49e2-a9fb-fd044bd68905")
        fields = dict(release_date=datetime.date(2026, 12, 5), artist_credit_name="Artist",
                      artist_mbids=[artist], release_group_primary_type="Album", release_tags=[],
                      listen_count=0)
        release_ids = (UUID(int=11), UUID(int=12))
        releases = [FreshRelease(release_name=name, release_mbid=release, release_group_mbid=group, **fields)
                    for name, release, group in zip(("Cached", "Uncached"), release_ids, (cached_group, uncached_group))]
        get_releases.return_value = releases, len(releases)

        with listens.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO mapping.mb_release_group_cache
                    (release_group_mbid, artist_mbids, artist_data, tag_data, release_group_data, recording_data)
                VALUES (:group, ARRAY[CAST(:artist AS uuid)], '{"artists":[{}]}', '{}',
                        jsonb_build_object('name', 'Fixture album', 'caa_id', NULL, 'caa_release_mbid', NULL), '{}')
            """), {"group": cached_group, "artist": artist})
        self.addCleanup(self.delete_release_group_fixture, cached_group)

        album = self.client.post(f"/album/{uncached_group}/")
        self.assertEqual(album.status_code, 404)
        self.assertIn("not found in the metadata cache", album.json["error"])
        response = self.client.get(self.custom_url_for("explore_api_v1.get_fresh_releases"))
        self.assert200(response)
        self.assertEqual(response.json["payload"]["total_count"], 2)
        self.assertEqual([(item["release_mbid"], item["album_page_available"])
                          for item in response.json["payload"]["releases"]],
                         [(str(release_ids[0]), True), (str(release_ids[1]), False)])

        with listens.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO mapping.mb_release_group_cache
                    (release_group_mbid, artist_mbids, artist_data, tag_data, release_group_data, recording_data)
                SELECT :uncached, artist_mbids, artist_data, tag_data, release_group_data, recording_data
                  FROM mapping.mb_release_group_cache
                 WHERE release_group_mbid = :cached
            """), {"uncached": uncached_group, "cached": cached_group})
        self.addCleanup(self.delete_release_group_fixture, uncached_group)
        response = self.client.get(self.custom_url_for("explore_api_v1.get_fresh_releases"))
        self.assert200(response)
        self.assertTrue(all(item["album_page_available"] for item in response.json["payload"]["releases"]))
        with patch("listenbrainz.webserver.views.entity_pages.get_entity_listener", return_value=None):
            album = self.client.post(f"/album/{uncached_group}/")
        self.assert200(album)
        self.assertEqual(album.json["release_group_mbid"], str(uncached_group))

    @staticmethod
    def delete_release_group_fixture(mbid):
        with listens.engine.begin() as connection:
            connection.execute(text("DELETE FROM mapping.mb_release_group_cache WHERE release_group_mbid = :mbid"),
                               {"mbid": mbid})

    def test_lb_radio(self):
        resp = self.client.get(self.custom_url_for('explore.index', path="lb-radio"))
        self.assert200(resp)
