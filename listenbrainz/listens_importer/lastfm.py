#!/usr/bin/python3

from uuid import UUID

import requests
from flask import current_app
from requests.adapters import HTTPAdapter
from urllib3 import Retry

from listenbrainz.db import listens as listens_db
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, LastfmUserNotRetryableException
from listenbrainz.domain.importer_service import ImporterService
from listenbrainz.domain.lastfm import LastfmService
from listenbrainz.listens_importer.base import ListensImporter
from listenbrainz.listenstore import LISTEN_MINIMUM_DATE
from listenbrainz.webserver import create_app
from listenbrainz.webserver.views.api_tools import LISTEN_TYPE_IMPORT, \
    LISTEN_TYPE_PLAYING_NOW


class BaseLastfmImporter(ListensImporter):

    def __init__(self, name: str, user_friendly_name: str, service: ImporterService, api_base_url: str, api_key: str):
        super(BaseLastfmImporter, self).__init__(
            name=name,
            user_friendly_name=user_friendly_name,
            service=service,
        )
        self.api_base_url = api_base_url
        self.api_key = api_key

    @staticmethod
    def convert_scrobble_to_listen(scrobble):
        """ Converts data retrieved from the last.fm API into a listen. """
        track_name = scrobble.get("name")
        track_mbid = scrobble.get("mbid")

        artist = scrobble.get("artist", {})
        artist_name = artist.get("#text")
        artist_mbid = artist.get("mbid")

        album = scrobble.get("album")
        album_name = album.get("#text")
        album_mbid = album.get("mbid")

        if "date" in scrobble:
            listened_at = int(scrobble["date"]["uts"])
            listen_type = LISTEN_TYPE_IMPORT
            listen = {"listened_at": listened_at}
        else:
            # todo: check now playing @attr
            listen_type = LISTEN_TYPE_PLAYING_NOW
            listen = {}

        if not track_name or not artist_name:
            return None, None

        track_metadata = {
            "artist_name": artist_name,
            "track_name": track_name,
        }
        if album_name:
            track_metadata["release_name"] = album_name

        additional_info = {
            "submission_client": "ListenBrainz lastfm importer v2"
        }
        if track_mbid:
            additional_info["lastfm_track_mbid"] = track_mbid
        if artist_mbid:
            additional_info["lastfm_artist_mbid"] = artist_mbid
        if album_mbid:
            additional_info["lastfm_release_mbid"] = album_mbid

        if additional_info:
            track_metadata["additional_info"] = additional_info

        listen["track_metadata"] = track_metadata
        return listen, listen_type


    @staticmethod
    def _unexpected_response_error(response) -> ExternalServiceAPIError:
        """ Build the error for a response that is not a usable API reply.

        The message is emailed to the user and shown on their import page, so an
        empty body or HTML page (such as a Cloudflare challenge) is summarised
        instead of left blank or included in full.
        """
        body = response.text.strip()
        if not body:
            body = f"received an empty response (HTTP {response.status_code})"
        elif body.startswith("<") or "html" in response.headers.get("Content-Type", ""):
            body = f"received an HTML page instead of an API response (HTTP {response.status_code})"
        return ExternalServiceAPIError("Error from the API while getting listens: %s" % body)

    def get_user_recent_tracks(self, session, user, page):
        """ Get user's recently played tracks from last.fm api. """
        latest_listened_at = user["latest_listened_at"] or LISTEN_MINIMUM_DATE
        params = {
            "method": "user.getrecenttracks",
            "format": "json",
            "api_key": self.api_key,
            "limit": 200,
            "user": user["external_user_id"],
            "from": int(latest_listened_at.timestamp()) + 1,
            "page": page
        }
        response = session.get(self.api_base_url, params=params)
        match response.status_code:
            case 200:
                try:
                    data = response.json()
                except requests.exceptions.JSONDecodeError:
                    raise self._unexpected_response_error(response)
                if "error" in data:
                    # Libre.fm uses code 7 for both empty ranges and missing users; delegate
                    # interpretation so the service-specific importer can distinguish them.
                    if isinstance(data["error"], dict) and str(data["error"].get("code")) == "7":
                        return self.handle_no_tracks_error(session, user)
                    raise ExternalServiceAPIError("Error from the API while getting listens: %s" % data.get("message", data["error"]))
                # Libre.fm returns a single dict instead of a list when there is
                # only one track; normalize to always be a list.
                if "recenttracks" in data:
                    tracks = data["recenttracks"].get("track")
                    if isinstance(tracks, dict):
                        data["recenttracks"]["track"] = [tracks]
                return data
            case 404:
                raise LastfmUserNotRetryableException("Last.FM user with username %s not found" % (params["user"],))
            case 429:
                raise ExternalServiceError("Encountered a rate limit.")
            case 400 | 403:
                try:
                    data = response.json()
                except requests.exceptions.JSONDecodeError:
                    raise self._unexpected_response_error(response)
                if "error" in data and data.get("error") == 17:
                    raise LastfmUserNotRetryableException(
                        "Please disable privacy mode in the settings of your Last.fm account to allow importing listens."
                    )
                raise self._unexpected_response_error(response)
            case _:
                raise self._unexpected_response_error(response)

    def handle_no_tracks_error(self, session, user):
        """ Called when the API returns error code 7 for recent tracks. By default this is
        treated as an empty range; subclasses can override it to tell an empty range apart
        from other causes, such as a missing user. """
        return {"recenttracks": {"@attr": {"totalPages": "0"}, "track": []}}

    def get_total_pages(self, session, user):
        response = self.get_user_recent_tracks(session, user, page=1)
        return int(response["recenttracks"]["@attr"]["totalPages"])

    def filter_existing_listens(self, user_id: int, listens: list[dict]) -> list[dict]:
        return listens

    def process_one_user(self, user: dict) -> int:
        """ Get recently played songs for this user and submit them to ListenBrainz.

        Returns:
            the number of recently played listens imported for the user
        """
        imported_listen_count = 0

        if not user.get("external_user_id"):
            raise LastfmUserNotRetryableException("Last.fm/Libre.fm username is empty")

        try:
            session = requests.Session()
            session.mount(
                "https://",
                HTTPAdapter(max_retries=Retry(
                    total=3,
                    backoff_factor=1,
                    allowed_methods=["GET"],
                    # retry on 400 because last.fm wraps some service errors in 400 errors
                    status_forcelist=[400, 413, 429, 500, 502, 503, 504]
                ))
            )

            initial_imported_listens = user["status"]["count"] if user["status"] else 0
            self.service.update_status(user["user_id"], "Importing", initial_imported_listens)

            pages = self.get_total_pages(session, user)

            for page in range(pages, 0, -1):
                current_app.logger.info("Processing page %s", page)
                response = self.get_user_recent_tracks(session, user, page)
                now_playing_listen, listens, latest_listened_at = self.parse_and_validate_listen_items(
                    self.convert_scrobble_to_listen,
                    response["recenttracks"]["track"]
                )

                if now_playing_listen is not None:
                    self.submit_listens_to_listenbrainz(user, [now_playing_listen], listen_type=LISTEN_TYPE_PLAYING_NOW)
                    current_app.logger.info('imported now playing listen for %s' % (str(user['musicbrainz_id']),))
                    imported_listen_count += 1

                if listens:
                    listens = self.filter_existing_listens(user["user_id"], listens)
                    if listens:
                        self.submit_listens_to_listenbrainz(user, listens, listen_type=LISTEN_TYPE_IMPORT)
                    # Advance past the entire page, even if every scrobble was already submitted.
                    self.service.update_latest_listen_ts(user['user_id'], latest_listened_at)
                    current_app.logger.info('imported %d listens for %s' % (len(listens), str(user['musicbrainz_id'])))
                    imported_listen_count += len(listens)
                
                self.service.update_status(user["user_id"], "Importing", initial_imported_listens + imported_listen_count)

            self.service.update_status(user["user_id"], "Synced", initial_imported_listens + imported_listen_count)

            return imported_listen_count
        except LastfmUserNotRetryableException as e:
            self.service.update_status(user["user_id"], "Error", initial_imported_listens, error_message=str(e), retry=False)
            self.notify_new_error(user, str(e), retry=False)
            raise e
        except ExternalServiceAPIError as e:
            self.service.update_status(user["user_id"], "Error", initial_imported_listens, error_message=str(e), retry=True)
            self.notify_new_error(user, str(e), retry=True)
            raise e

    def process_all_users(self):
        result = super().process_all_users()
        self.exclude_error = not self.exclude_error
        return result


class LastfmImporter(BaseLastfmImporter):

    def __init__(self):
        super().__init__(
            name="LastfmImporter",
            user_friendly_name="Last.fm",
            service=LastfmService(),
            api_key=current_app.config["LASTFM_API_KEY"],
            api_base_url=current_app.config["LASTFM_API_URL"],
        )

    @staticmethod
    def _matches_navidrome(scrobble: dict, existing: dict) -> bool:
        for field in ("artist_name", "track_name", "release_name"):
            if (scrobble.get(field) or "").lower() != (existing.get(field) or "").lower():
                return False

        info = scrobble["additional_info"]
        submitted = existing["additional_info"]
        try:
            if info.get("lastfm_artist_mbid") and submitted.get("artist_mbids"):
                if UUID(info["lastfm_artist_mbid"]) not in map(UUID, submitted["artist_mbids"]):
                    return False
            for lastfm_key, key in (("lastfm_track_mbid", "recording_mbid"), ("lastfm_release_mbid", "release_mbid")):
                if info.get(lastfm_key) and submitted.get(key) and UUID(info[lastfm_key]) != UUID(submitted[key]):
                    return False
        except (AttributeError, ValueError):
            # Keep the play if a supplied MBID cannot be compared.
            return False
        return True

    def filter_existing_listens(self, user_id: int, listens: list[dict]) -> list[dict]:
        # Last.fm omits duration, so the same play can get a different MSID from Navidrome's submission.
        existing = listens_db.get_navidrome_listens(user_id, [listen["listened_at"] for listen in listens])
        return [
            listen for listen in listens
            if not any(self._matches_navidrome(listen["track_metadata"], metadata)
                       for metadata in existing.get(listen["listened_at"], []))
        ]


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        importer = LastfmImporter()
        importer.main()
