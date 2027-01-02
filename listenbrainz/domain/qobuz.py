import hashlib
import re
import time
from typing import Optional
from urllib.parse import urlencode

import requests
from flask import current_app
from requests.adapters import HTTPAdapter, Retry

from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth
from listenbrainz.domain.external_service import ExternalService, ExternalServiceError, ExternalServiceAPIError, \
    ExternalServiceInvalidGrantError
from listenbrainz.webserver import db_conn

QOBUZ_API_URL = "https://www.qobuz.com/api.json/0.2"
QOBUZ_OAUTH_URL = "https://www.qobuz.com/signin/oauth"
QOBUZ_REQUEST_TIMEOUT = 10
QOBUZ_SEARCH_LIMIT = 10

# Qobuz audio formats: 5 = MP3 320kbps, 6 = FLAC 16-bit/44.1kHz, 7 = FLAC 24-bit up to 96kHz,
# 27 = FLAC 24-bit up to 192kHz.
QOBUZ_VALID_FORMAT_IDS = {5, 6, 7, 27}
QOBUZ_DEFAULT_FORMAT_ID = 6

_NORMALIZE_RE = re.compile(r"[^\w]+", re.UNICODE)


def _normalize(text: Optional[str]) -> str:
    if not text:
        return ""
    return _NORMALIZE_RE.sub(" ", text.lower()).strip()


class QobuzService(ExternalService):
    """ Lets a user play music from their Qobuz subscription in BrainzPlayer.

    Users connect with the Qobuz OAuth flow if the server has Qobuz OAuth credentials (QOBUZ_OAUTH_PRIVATE_KEY).
    Otherwise, they log in once with their Qobuz email and password, which are only forwarded to Qobuz to
    obtain a user auth token and are never stored. Either way, the token is stored in the access_token column of external_service_oauth and is never sent to
    the browser: the frontend asks ListenBrainz to search Qobuz and to sign stream URL requests.
    """

    def __init__(self):
        super(QobuzService, self).__init__(ExternalServiceType.QOBUZ)
        self.app_id = current_app.config.get("QOBUZ_APP_ID")
        self.app_secret = current_app.config.get("QOBUZ_APP_SECRET")
        self.oauth_private_key = current_app.config.get("QOBUZ_OAUTH_PRIVATE_KEY")
        self.api_url = current_app.config.get("QOBUZ_API_URL", QOBUZ_API_URL).rstrip("/")
        self.oauth_url = current_app.config.get("QOBUZ_OAUTH_URL", QOBUZ_OAUTH_URL)
        self.redirect_url = current_app.config.get("QOBUZ_REDIRECT_URI")
        format_id = current_app.config.get("QOBUZ_STREAM_FORMAT_ID", QOBUZ_DEFAULT_FORMAT_ID)
        self.format_id = format_id if format_id in QOBUZ_VALID_FORMAT_IDS else QOBUZ_DEFAULT_FORMAT_ID

        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=2, backoff_factor=0.5, allowed_methods=["GET"], status_forcelist=[502, 503, 504]
        )))

    def is_configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def is_oauth_configured(self) -> bool:
        return self.is_configured() and bool(self.oauth_private_key and self.redirect_url)

    def user_oauth_token_has_expired(self, user: dict, within_minutes: int = 5) -> bool:
        # Qobuz user auth tokens have no known expiry and cannot be refreshed,
        # an expired token is detected when Qobuz rejects it.
        return False

    def get_authorize_url(self, state: str) -> str:
        """ URL of the Qobuz sign-in page for the OAuth flow.

        Qobuz does not have a separate state parameter, so the state is put in the query string of the
        redirect url. Qobuz appends ``code_autorisation`` to the redirect url once the user has signed in.
        """
        separator = "&" if "?" in self.redirect_url else "?"
        redirect_url = f"{self.redirect_url}{separator}{urlencode({'state': state})}"
        return f"{self.oauth_url}?{urlencode({'ext_app_id': self.app_id, 'redirect_url': redirect_url})}"

    def exchange_code(self, code: str) -> dict:
        """ Exchange the ``code_autorisation`` returned by the Qobuz OAuth flow for a user auth token.

        Returns:
            a dict with the user_auth_token and the Qobuz user id
        """
        data = self._request("oauth/callback", {"code": code, "private_key": self.oauth_private_key})
        token = data.get("token")
        if not token:
            raise ExternalServiceAPIError("Qobuz did not return an authentication token.")
        user_id = data.get("user_id")
        return {"user_auth_token": token, "external_user_id": str(user_id) if user_id else None}

    def connect_user_with_code(self, user_id: int, code: str):
        """ Finish the Qobuz OAuth flow and store the user auth token for the ListenBrainz user. """
        self._save_token(user_id, self.exchange_code(code))

    def _request(self, endpoint: str, params: dict, user_auth_token: Optional[str] = None) -> dict:
        if not self.is_configured():
            raise ExternalServiceError("Qobuz is not configured on this server.")

        headers = {"X-App-Id": str(self.app_id)}
        if user_auth_token:
            headers["X-User-Auth-Token"] = user_auth_token
        params = {**params, "app_id": self.app_id}

        try:
            response = self.session.get(f"{self.api_url}/{endpoint}", params=params, headers=headers,
                                        timeout=QOBUZ_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            raise ExternalServiceAPIError(f"Unable to connect to Qobuz: {e}")

        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code in (401, 403):
            message = data.get("message") or "Qobuz rejected the credentials."
            raise ExternalServiceInvalidGrantError(message)
        if response.status_code == 400:
            raise ExternalServiceError(data.get("message") or "Invalid request to Qobuz.")
        if response.status_code != 200:
            raise ExternalServiceAPIError(
                f"Qobuz API returned status {response.status_code}: {data.get('message', response.text[:200])}"
            )
        return data

    def login(self, email: str, password: str) -> dict:
        """ Exchange a Qobuz email and password for a user auth token.

        Returns:
            a dict with the user_auth_token and the Qobuz user id
        Raises:
            ExternalServiceInvalidGrantError if the credentials are wrong
            ExternalServiceError if the account cannot stream (free account)
        """
        password_md5 = hashlib.md5(password.encode("utf-8")).hexdigest()
        data = self._request("user/login", {"email": email, "password": password_md5})

        token = data.get("user_auth_token")
        user = data.get("user") or {}
        if not token:
            raise ExternalServiceAPIError("Qobuz did not return an authentication token.")

        credential = user.get("credential") or {}
        if not credential.get("parameters"):
            raise ExternalServiceError(
                "This Qobuz account does not have an active subscription that allows streaming."
            )

        return {"user_auth_token": token, "external_user_id": str(user["id"]) if user.get("id") else None}

    def connect_user(self, user_id: int, email: str, password: str):
        """ Log in to Qobuz and store the resulting user auth token for the ListenBrainz user. """
        self._save_token(user_id, self.login(email, password))

    def _save_token(self, user_id: int, result: dict):
        external_service_oauth.save_token(
            db_conn,
            user_id=user_id,
            service=self.service,
            access_token=result["user_auth_token"],
            refresh_token=None,
            token_expires_ts=None,
            record_listens=False,
            scopes=[],
            external_user_id=result["external_user_id"],
        )

    def get_user_auth_token(self, user_id: int) -> Optional[str]:
        user = self.get_user(user_id)
        if not user:
            return None
        return user["access_token"]

    @staticmethod
    def _serialize_track(track: dict) -> dict:
        album = track.get("album") or {}
        image = album.get("image") or {}
        performer = track.get("performer") or {}
        album_artist = album.get("artist") or {}
        title = track.get("title") or ""
        if track.get("version"):
            title = f"{title} ({track['version']})"
        return {
            "id": track.get("id"),
            "title": title,
            "artist": performer.get("name") or album_artist.get("name") or "",
            "album": album.get("title") or "",
            "album_id": album.get("id"),
            "duration": track.get("duration"),
            "isrc": track.get("isrc"),
            "image": image.get("large") or image.get("small") or image.get("thumbnail"),
        }

    def search_track(self, user_auth_token: str, track_name: Optional[str], artist_name: Optional[str],
                     isrc: Optional[str] = None) -> Optional[dict]:
        """ Find the Qobuz track that best matches the given metadata.

        An ISRC match is preferred. Otherwise, the first streamable result whose artist matches is returned,
        falling back to the first streamable result.
        """
        if isrc:
            items = self._search(user_auth_token, isrc)
            for item in items:
                if item.get("streamable") and (item.get("isrc") or "").upper() == isrc.upper():
                    return self._serialize_track(item)

        query = " ".join(part for part in (artist_name, track_name) if part)
        if not query:
            return None

        items = [item for item in self._search(user_auth_token, query) if item.get("streamable")]
        if not items:
            return None

        normalized_artist = _normalize(artist_name)
        normalized_track = _normalize(track_name)
        if normalized_artist:
            for item in items:
                serialized = self._serialize_track(item)
                item_artist = _normalize(serialized["artist"])
                if normalized_artist in item_artist or item_artist in normalized_artist:
                    if not normalized_track or normalized_track in _normalize(item.get("title")):
                        return serialized
        return self._serialize_track(items[0])

    def _search(self, user_auth_token: str, query: str) -> list:
        data = self._request("track/search", {"query": query, "limit": QOBUZ_SEARCH_LIMIT}, user_auth_token)
        return (data.get("tracks") or {}).get("items") or []

    def get_request_signature(self, track_id: int, format_id: int, timestamp: str) -> str:
        """ Qobuz requires stream URL requests to be signed with the application secret. """
        raw = f"trackgetFileUrlformat_id{format_id}intentstreamtrack_id{track_id}{timestamp}{self.app_secret}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def get_stream_url(self, user_auth_token: str, track_id: int) -> dict:
        """ Get a short-lived URL to stream the given Qobuz track.

        Raises:
            ExternalServiceError if Qobuz only offers a 30 second sample, which means the user's subscription
            does not allow streaming the track.
        """
        timestamp = str(int(time.time()))
        params = {
            "track_id": track_id,
            "format_id": self.format_id,
            "intent": "stream",
            "request_ts": timestamp,
            "request_sig": self.get_request_signature(track_id, self.format_id, timestamp),
        }
        data = self._request("track/getFileUrl", params, user_auth_token)
        if data.get("sample") or not data.get("url"):
            raise ExternalServiceError("Qobuz only allows a preview of this track for your account.")
        return {
            "url": data["url"],
            "mime_type": data.get("mime_type"),
            "duration": data.get("duration"),
            "format_id": data.get("format_id"),
        }
