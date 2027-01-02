"""Playback-only Bandcamp connections using the Subsonic API."""
import json
import logging
import time

from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, ExternalServiceInvalidGrantError
from listenbrainz.domain.subsonic import SubsonicClient, SubsonicError
from listenbrainz.webserver import db_conn

BANDCAMP_SUBSONIC_URL = "https://bandcamp.com/api/subsonic"
logger = logging.getLogger(__name__)


class BandcampService:
    service = ExternalServiceType.BANDCAMP

    def __init__(self):
        self.client = SubsonicClient(BANDCAMP_SUBSONIC_URL, "Bandcamp", suffix=".view", logger=logger)

    @staticmethod
    def auth_from_token(token):
        if not token:
            return {}
        return json.loads(token["access_token"])

    def get_user(self, user_id):
        return self.auth_from_token(external_service_oauth.get_token(db_conn, user_id, self.service))

    def connect_user(self, user_id, username, password):
        # Bandcamp's generated Subsonic credentials can pick up surrounding
        # whitespace when copied from Fan Settings. Normalize before hashing.
        username = username.strip()
        password = password.strip()
        if not username or not password:
            raise ExternalServiceError("Bandcamp Subsonic username and password are required.")
        token, salt = self.client.generate_token(password)
        # Store the reusable token pair, not the password.
        auth = {"username": username, "md5_auth_token": token, "salt": salt}
        started = time.monotonic()
        logger.info("Bandcamp connection verification started user_id=%s", user_id)
        try:
            # Bandcamp's ping succeeds without credentials. Verify collection access instead.
            result = self.client.request(
                "getAlbumList2", auth, {"type": "alphabeticalByName", "size": 1, "offset": 0}, user_id=user_id,
            )
        except SubsonicError as error:
            if error.http_status == 500:
                # Bandcamp also uses a bare HTTP 500 for invalid credentials.
                raise ExternalServiceAPIError(
                    "Bandcamp returned HTTP 500 while verifying your connection. "
                    "This can mean invalid Subsonic credentials or a Bandcamp service error. "
                    "Check the generated credentials in Bandcamp Fan Settings and try again."
                ) from None
            if error.stage == "subsonic_error" and error.is_authentication_error:
                raise ExternalServiceError(
                    "Bandcamp rejected your Subsonic credentials. Generate new credentials in Bandcamp Fan Settings."
                ) from None
            if error.stage == "request":
                message = ("Bandcamp timed out while verifying your connection. Please try again." if error.timed_out
                           else "Could not reach Bandcamp to verify your connection. Please try again.")
                raise ExternalServiceAPIError(message) from None
            raise ExternalServiceAPIError(str(error)) from None
        if not isinstance(result.get("albumList2"), dict):
            logger.warning("Bandcamp connection failed user_id=%s stage=missing_album_list", user_id)
            raise ExternalServiceAPIError("Bandcamp returned no collection data while verifying your connection.")

        external_service_oauth.save_token(
            db_conn, user_id=user_id, service=self.service,
            access_token=json.dumps(auth), refresh_token=None, token_expires_ts=None,
            record_listens=False, scopes=[], external_user_id=username,
        )
        logger.info("Bandcamp connection saved user_id=%s elapsed_ms=%d",
                    user_id, (time.monotonic() - started) * 1000)
        return auth

    def search(self, user_id, query):
        """Search only the current user's collection; never accept a client URL or credentials."""
        auth = self.get_user(user_id)
        if not auth:
            raise ExternalServiceInvalidGrantError("Please reconnect Bandcamp.")
        try:
            result = self.client.request("search3", auth, {
                "query": query, "artistCount": 0, "artistOffset": 0, "albumCount": 0, "albumOffset": 0,
                "songCount": 50, "songOffset": 0,
            }, user_id=user_id)
        except SubsonicError as error:
            if error.is_authentication_error:
                raise ExternalServiceInvalidGrantError("Please reconnect Bandcamp.") from None
            raise ExternalServiceAPIError(str(error)) from None
        search_result = result.get("searchResult3")
        songs = search_result.get("song", []) if isinstance(search_result, dict) else None
        if not isinstance(songs, list) or any(not isinstance(song, dict) for song in songs):
            logger.warning("Bandcamp search failed user_id=%s stage=invalid_songs", user_id)
            raise ExternalServiceAPIError("Bandcamp returned an invalid search response.")
        # Return only player metadata, not arbitrary fields or upstream error bodies.
        fields = {"id", "title", "artist", "album", "albumId", "duration", "coverArt"}
        return [{key: value for key, value in song.items() if key in fields} for song in songs[:50]]

    def remove_user(self, user_id):
        external_service_oauth.delete_token(db_conn, user_id, self.service, remove_import_log=True)
