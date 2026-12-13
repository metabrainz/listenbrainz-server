from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text

from listenbrainz.db import listens
from listenbrainz.tests.integration import IntegrationTestCase


class PopularityApiTestCase(IntegrationTestCase):
    def test_repeating_mbids_does_not_multiply_popularity(self):
        for entity in ("recording", "artist", "release", "release_group"):
            with self.subTest(entity=entity):
                mbid, native_only, archive_only, missing = (str(uuid4()) for _ in range(4))
                self.seed_counts(entity, mbid, native_only, archive_only)

                def fetch(ids):
                    response = self.client.post(
                        f"/1/popularity/{entity.replace('_', '-')}",
                        json={f"{entity}_mbids": ids},
                    )
                    self.assert200(response)
                    return response.json

                def row(id_, counts):
                    return {f"{entity}_mbid": id_, "total_listen_count": counts[0], "total_user_count": counts[1]}

                self.assertEqual(fetch([mbid]), [row(mbid, (14, 4))])
                self.assertEqual(fetch([missing, mbid, native_only, mbid, archive_only, mbid.upper()]), [
                    row(missing, (None, None)), row(mbid, (14, 4)), row(native_only, (5, 1)),
                    row(mbid, (14, 4)), row(archive_only, (11, 3)), row(mbid.upper(), (14, 4)),
                ])
                self.assertEqual(fetch([mbid] * 1000), [row(mbid, (14, 4))] * 1000)

    @patch("listenbrainz.webserver.views.entity_pages.get_entity_listener", return_value=None)
    @patch("listenbrainz.webserver.views.entity_pages.fetch_release_group_metadata")
    def test_album_tracks_sharing_a_recording_keep_the_same_counts(self, metadata, _):
        recording, native_only, archive_only, release_group = (str(uuid4()) for _ in range(4))
        self.seed_counts("recording", recording, native_only, archive_only)
        metadata.return_value = {release_group: {
            "release_group": {"caa_id": None, "caa_release_mbid": None},
            "recording": {"mediums": [
                {"tracks": [{"recording_mbid": recording}]},
                {"tracks": [{"recording_mbid": native_only}, {"recording_mbid": recording}]},
            ]},
        }}
        response = self.client.post(f"/album/{release_group}/")
        self.assert200(response)
        tracks = [track for medium in response.json["mediums"] for track in medium["tracks"]]
        self.assertEqual(
            [(track["recording_mbid"], track["total_listen_count"], track["total_user_count"]) for track in tracks],
            [(recording, 14, 4), (native_only, 5, 1), (recording, 14, 4)],
        )

    def seed_counts(self, entity, mbid, native_only, archive_only):
        self.addCleanup(self.delete_counts, entity, mbid, native_only, archive_only)
        with listens.engine.begin() as connection:
            connection.execute(text(f"""
                INSERT INTO popularity.{entity} ({entity}_mbid, total_listen_count, total_user_count)
                VALUES (:shared, 7, 2), (:native, 5, 1)
            """), {"shared": mbid, "native": native_only})
            connection.execute(text(f"""
                INSERT INTO popularity.mlhd_{entity} ({entity}_mbid, total_listen_count, total_user_count)
                VALUES (:shared, 7, 2), (:archive, 11, 3)
            """), {"shared": mbid, "archive": archive_only})

    @staticmethod
    def delete_counts(entity, mbid, native_only, archive_only):
        with listens.engine.begin() as connection:
            for table in (entity, f"mlhd_{entity}"):
                connection.execute(text(f"""
                    DELETE FROM popularity.{table}
                    WHERE {entity}_mbid = ANY(CAST(:mbids AS uuid[]))
                """), {"mbids": [mbid, native_only, archive_only]})
