"""Playback-only Bandcamp connections using the Subsonic API."""
import hashlib
import json
import logging
import secrets
import time

import requests

from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, ExternalServiceInvalidGrantError
from listenbrainz.webserver import db_conn

BANDCAMP_SUBSONIC_URL = "https://bandcamp.com/api/subsonic"
logger = logging.getLogger(__name__)


class BandcampService:
    service = ExternalServiceType.BANDCAMP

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
        salt = secrets.token_hex(16)
        # Subsonic requires MD5(password + salt). Keep the reusable token pair,
        # not the password; reconnecting replaces it when credentials change.
        auth = {
            "username": username,
            "md5_auth_token": hashlib.md5((password + salt).encode()).hexdigest(),
            "salt": salt,
        }
        params = {
            "u": username, "t": auth["md5_auth_token"], "s": salt,
            "v": "1.16.1", "c": "listenbrainz", "f": "json",
            "type": "alphabeticalByName", "size": 1, "offset": 0,
        }
        started = time.monotonic()
        endpoint = f"{BANDCAMP_SUBSONIC_URL}/rest/getAlbumList2.view"
        logger.info("Bandcamp connection verification started user_id=%s endpoint=%s", user_id, endpoint)
        try:
            # Bandcamp's ping succeeds without credentials. Read a bounded part
            # of the collection instead to verify that authentication works.
            response = requests.get(endpoint, params=params, timeout=10)
        except requests.RequestException as error:
            # Exception messages and tracebacks can include credential-bearing URLs.
            logger.warning(
                "Bandcamp connection failed user_id=%s stage=request exception_type=%s elapsed_ms=%d",
                user_id, type(error).__name__, (time.monotonic() - started) * 1000,
            )
            if isinstance(error, requests.Timeout):
                raise ExternalServiceAPIError("Bandcamp timed out while verifying your connection. Please try again.") from None
            raise ExternalServiceAPIError("Could not reach Bandcamp to verify your connection. Please try again.") from None

        def log_failure(reason, error_code=None):
            # Log response metadata only, never raw bodies, headers, query strings,
            # usernames, passwords, or tokens. Bandcamp may echo credentials in errors.
            content_type = response.headers.get("Content-Type", "")
            response_format = "json" if "json" in content_type else "xml" if "xml" in content_type else "other"
            logger.warning(
                "Bandcamp connection failed user_id=%s endpoint=%s stage=%s "
                "http_status=%s response_format=%s response_bytes=%d subsonic_error_code=%s elapsed_ms=%d",
                user_id, endpoint, reason, response.status_code, response_format,
                len(response.content), error_code, (time.monotonic() - started) * 1000,
            )

        if not response.ok:
            log_failure("http")
            if response.status_code == 500:
                # Bandcamp also uses a bare HTTP 500 for invalid credentials.
                # Keep this an upstream error: it can still be a server fault.
                raise ExternalServiceAPIError(
                    "Bandcamp returned HTTP 500 while verifying your connection. "
                    "This can mean invalid Subsonic credentials or a Bandcamp service error. "
                    "Check the generated credentials in Bandcamp Fan Settings and try again."
                )
            raise ExternalServiceAPIError(
                f"Bandcamp returned HTTP {response.status_code} while verifying your connection. Please try again."
            )
        try:
            payload = response.json()
        except ValueError:
            log_failure("invalid_json")
            raise ExternalServiceAPIError("Bandcamp returned an invalid JSON response while verifying your connection.") from None

        result = payload.get("subsonic-response") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            log_failure("missing_subsonic_response")
            raise ExternalServiceAPIError("Bandcamp returned an unexpected response while verifying your connection.")
        if result.get("status") != "ok":
            error = result.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            code = code if type(code) is int else None
            log_failure("subsonic_error", code)
            if code in {40, 41, 42, 43, 44}:
                raise ExternalServiceError("Bandcamp rejected your Subsonic credentials. Generate new credentials in Bandcamp Fan Settings.")
            code_description = f" (Subsonic error {code})" if code is not None else ""
            raise ExternalServiceAPIError(f"Bandcamp could not access your collection{code_description}. Please try again.")
        if not isinstance(result.get("albumList2"), dict):
            log_failure("missing_album_list")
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
        params = {
            "u": auth["username"], "t": auth["md5_auth_token"], "s": auth["salt"],
            "v": "1.16.1", "c": "listenbrainz", "f": "json", "query": query,
            "artistCount": 0, "artistOffset": 0, "albumCount": 0, "albumOffset": 0,
            "songCount": 50, "songOffset": 0,
        }
        try:
            response = requests.get(f"{BANDCAMP_SUBSONIC_URL}/rest/search3.view", params=params, timeout=10)
        except requests.RequestException as error:
            logger.warning("Bandcamp search failed user_id=%s stage=request exception_type=%s",
                           user_id, type(error).__name__)
            raise ExternalServiceAPIError("Could not reach Bandcamp to search your collection.") from None
        if not response.ok:
            logger.warning("Bandcamp search failed user_id=%s stage=http http_status=%s response_bytes=%d",
                           user_id, response.status_code, len(response.content))
            if response.status_code in {401, 403}:
                raise ExternalServiceInvalidGrantError("Please reconnect Bandcamp.")
            raise ExternalServiceAPIError(f"Bandcamp search returned HTTP {response.status_code}. Please try again.")
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Bandcamp search failed user_id=%s stage=invalid_json", user_id)
            raise ExternalServiceAPIError("Bandcamp returned an invalid search response.") from None
        result = payload.get("subsonic-response") if isinstance(payload, dict) else None
        if not isinstance(result, dict) or result.get("status") != "ok":
            error = result.get("error") if isinstance(result, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            code = code if type(code) is int else None
            logger.warning("Bandcamp search failed user_id=%s stage=subsonic_error subsonic_error_code=%s", user_id, code)
            if code in {40, 41, 42, 43, 44}:
                raise ExternalServiceInvalidGrantError("Please reconnect Bandcamp.")
            raise ExternalServiceAPIError("Bandcamp could not search your collection. Please try again.")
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
