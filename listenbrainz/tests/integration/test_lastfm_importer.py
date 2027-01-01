import time
from unittest.mock import patch

import requests_mock

from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth, listens_importer
from listenbrainz.listens_importer.lastfm import LastfmImporter
from listenbrainz.listens_importer.librefm import LibrefmImporter
from listenbrainz.tests.integration import ListenAPIIntegrationTestCase
from listenbrainz.webserver import listenstore_connection


class LastfmImporterTestCase(ListenAPIIntegrationTestCase):

    listened_at = 1700000000

    def setUp(self):
        super().setUp()
        self.scrobble = {
            "artist": {"#text": "Test Artist"},
            "name": "Test Track",
            "album": {"#text": "Test Album"},
            "date": {"uts": str(self.listened_at)},
        }

    def _wait_for_track(self, track_name):
        # Poll PostgreSQL directly to avoid caching a partial result while the writer is running.
        for _ in range(50):
            listens = listenstore_connection.store.fetch_listens(self.user)
            if any(listen.data["track_name"] == track_name for listen in listens):
                return listens
            time.sleep(0.1)
        self.fail(f"Timed out waiting for the listen writer to save {track_name!r}")

    def _submit_listen(self, client="navidrome", **info):
        response = self.send_data({
            "listen_type": "single",
            "payload": [{
                "listened_at": self.listened_at,
                "track_metadata": {
                    "artist_name": "Test Artist",
                    "track_name": "Test Track",
                    "release_name": "Test Album",
                    "additional_info": {"submission_client": client, "duration_ms": 210000, **info},
                },
            }],
        })
        self.assert200(response)
        self._wait_for_track("Test Track")

    def _import_lastfm(self, tracks):
        external_service_oauth.save_token(
            self.db_conn, user_id=self.user["id"], service=ExternalServiceType.LASTFM,
            access_token=None, refresh_token=None, token_expires_ts=None,
            record_listens=True, scopes=[], external_user_id="lastfm_user",
        )
        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], json={
                "recenttracks": {"@attr": {"totalPages": "1"}, "track": tracks},
            })
            self.assertEqual(LastfmImporter().process_all_users(), (1, 0))
        return listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)

    def test_lastfm_import_preserves_existing_navidrome_listen(self):
        """LB-2056: importing the same play without its duration should not duplicate it."""
        self._submit_listen()
        next_track = {**self.scrobble, "name": "Next Track", "date": {"uts": str(self.listened_at + 210)}}
        status = self._import_lastfm([next_track, self.scrobble])

        # Wait for the other track in the same batch so the original listen alone cannot pass the test.
        listens = self._wait_for_track("Next Track")
        clients = [
            listen.data["additional_info"]["submission_client"]
            for listen in listens if listen.ts_since_epoch == self.listened_at
        ]
        self.assertEqual(clients, ["navidrome"])
        self.assertEqual(status["status"]["count"], 1)

    def test_duplicate_only_page_advances_checkpoint(self):
        self._submit_listen(client="Navidrome")
        self.scrobble["name"] = "test track"
        with patch.object(LastfmImporter, "submit_listens_to_listenbrainz") as submit:
            status = self._import_lastfm([self.scrobble])
            submit.assert_not_called()
        self.assertEqual(status["latest_listened_at"], self.listened_at)
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["status"]["state"], "Synced")

    def test_equivalent_mbid_formats_do_not_duplicate_a_play(self):
        recording = "9fb637ad-414f-47bf-93b2-7ddc3dfd5f08"
        artist = "642a59bc-c781-40cc-869f-891aed8e5ccd"
        release = "ecbf9cab-17f4-4913-bce5-97da7d4ce48b"
        self._submit_listen(recording_mbid=recording.upper(), artist_mbids=[artist], release_mbid=release)
        self.scrobble["mbid"] = recording
        self.scrobble["artist"]["mbid"] = artist.replace("-", "")
        self.scrobble["album"]["mbid"] = release.upper()

        status = self._import_lastfm([self.scrobble])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.listened_at)

    def test_playing_now_survives_duplicate_history(self):
        self._submit_listen()
        playing_now = self.scrobble.copy()
        del playing_now["date"]
        self._import_lastfm([playing_now, self.scrobble])

        response = self.client.get(self.custom_url_for("api_v1.get_playing_now", user_name=self.user["musicbrainz_id"]))
        self.assert200(response)
        self.assertEqual(response.json["payload"]["listens"][0]["track_metadata"]["track_name"], "Test Track")

    def test_keep_distinct_plays(self):
        mbid = "9fb637ad-414f-47bf-93b2-7ddc3dfd5f08"
        other_mbid = "642a59bc-c781-40cc-869f-891aed8e5ccd"
        self._submit_listen(recording_mbid=mbid, release_mbid=mbid, artist_mbids=[mbid])
        variants = [
            {"date": {"uts": str(self.listened_at + 1)}},
            {"name": "Other Track"},
            {"artist": {"#text": "Other Artist"}},
            {"album": {"#text": "Other Album"}},
            {"mbid": other_mbid},
            {"mbid": "invalid-mbid"},
            {"artist": {**self.scrobble["artist"], "mbid": other_mbid}},
            {"album": {**self.scrobble["album"], "mbid": other_mbid}},
        ]
        with self.app.app_context():
            importer = LastfmImporter()
            listens = [
                importer.convert_scrobble_to_listen({**self.scrobble, **variant})[0]
                for variant in variants
            ]
            same, _ = importer.convert_scrobble_to_listen(self.scrobble)
            self.assertEqual(importer.filter_existing_listens(self.user["id"], [same, *listens]), listens)
            self.assertEqual(importer.filter_existing_listens(self.user2["id"], [same]), [same])
            self.assertEqual(LibrefmImporter().filter_existing_listens(self.user["id"], [same]), [same])

    def test_keep_listen_from_another_client(self):
        self._submit_listen(client="another player")
        with self.app.app_context():
            importer = LastfmImporter()
            same, _ = importer.convert_scrobble_to_listen(self.scrobble)
            self.assertEqual(importer.filter_existing_listens(self.user["id"], [same]), [same])
