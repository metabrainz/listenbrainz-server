from typing import Optional
from datetime import datetime
from cryptography.fernet import Fernet
from flask import current_app

from listenbrainz.db import navidrome as db_navidrome
from listenbrainz.webserver import db_conn
import listenbrainz.db.feedback as db_feedback
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError
from listenbrainz.domain.subsonic import SubsonicClient, SubsonicError
from listenbrainz.domain.service_urls import normalize_service_url
from listenbrainz.mbid_mapping_writer.mbid_mapper import MBIDMapper, MATCH_TYPE_MED_QUALITY, MATCH_TYPE_HIGH_QUALITY, MATCH_TYPE_EXACT_MATCH
from listenbrainz.mbid_mapping_writer.typesense_utils import TypesenseUnavailable

NAVIDROME_API_RETRIES = 3


class NavidromeService:

    def __init__(self):
        _encryption_key = current_app.config.get("NAVIDROME_ENCRYPTION_KEY")
        self.encryption_key = _encryption_key.encode("utf-8") if _encryption_key else None

    def _encrypt_password(self, password: str) -> str:
        """Encrypt password for storage"""
        f = Fernet(self.encryption_key)
        return f.encrypt(password.encode("utf-8")).decode("utf-8")

    def _decrypt_password(self, encrypted_password: str) -> str:
        """Decrypt password for API requests"""
        f = Fernet(self.encryption_key)
        return f.decrypt(encrypted_password.encode("utf-8")).decode("utf-8")

    @staticmethod
    def generate_token(password: str) -> tuple[str, str]:
        """Generate fresh token for API requests

            Args:
                password: plaintext password

            Returns: tuple of token and salt
        """
        return SubsonicClient.generate_token(password)

    def authenticate(self, host_url: str, username: str, password: str) -> str:
        """Verify Subsonic credentials before encrypting the password for storage."""
        token, salt = self.generate_token(password)
        client = SubsonicClient(host_url, "Navidrome", version="1.16.0", client_name="ListenBrainz")
        try:
            client.request("ping", {"username": username, "md5_auth_token": token, "salt": salt})
        except SubsonicError as error:
            if error.is_authentication_error:
                raise ExternalServiceError("Wrong username or password. Please check your Navidrome credentials.") from None
            raise ExternalServiceAPIError(str(error)) from None
        return self._encrypt_password(password)

    def connect_user(self, user_id: int, host_url: str, username: str, password: str) -> int:
        """Connect a user to Navidrome (one connection per user)"""
        try:
            normalized_host_url = normalize_service_url(host_url)
            encrypted_password = self.authenticate(normalized_host_url, username, password)
            token_id = db_navidrome.save_user_token(
                db_conn,
                user_id=user_id,
                host_url=normalized_host_url,
                username=username,
                encrypted_password=encrypted_password
            )
            return token_id
        except (ExternalServiceError, ExternalServiceAPIError):
            raise
        except Exception as e:
            raise ExternalServiceError(f"Connection failed: {str(e)}")

    def get_user(self, user_id: int, include_token: bool = True) -> Optional[dict[str, str]]:
        """Retrieve navidrome connection details and generate fresh authentication parameters,
           if include_token is True, to make API requests.
        """
        connection = db_navidrome.get_user_token(db_conn, user_id)
        if not connection:
            return None
        return self.get_auth_params(user_id, connection, include_token)

    def get_auth_params(self, user_id: int, connection: dict, include_token: bool = True) -> Optional[dict[str, str]]:
        """Generate the authentication parameters for an already fetched Navidrome connection.

        Args:
            user_id: the ListenBrainz row ID of the user, for logging
            connection: a dict with the connection's encrypted_password, username and host_url
            include_token: whether to decrypt the password and generate a fresh token and salt
        """
        try:
            if include_token:
                encrypted_password = connection["encrypted_password"]
                password = self._decrypt_password(encrypted_password)
                token, salt = self.generate_token(password)
            else:
                token, salt = None, None

            instance_url = connection["host_url"].rstrip('/')

            return {
                "md5_auth_token": token,
                "salt": salt,
                "instance_url": instance_url,
                "username": connection["username"],
            }
        except Exception as e:
            current_app.logger.error(f"Failed to generate auth params for user {user_id}: {str(e)}")
            return None

    def remove_user(self, user_id: int):
        """Remove user's Navidrome connection (same as Funkwhale)"""
        try:
            db_navidrome.delete_user_token(db_conn, user_id)
        except Exception as e:
            current_app.logger.error(f"Failed to remove Navidrome token for user {user_id}: {str(e)}")
            raise


def import_starred_tracks(user_id, navidrome_url, auth_token, salt, username):
    """
    Import starred songs from Navidrome.
    
    Args:
        user_id (int): The ListenBrainz user ID.
        navidrome_url (str): The Navidrome server URL.
        auth_token (str): The Subsonic auth token (md5(password + salt)).
        salt (str): The salt used for the auth token.
        username (str): The Navidrome username.
        
    Returns:
        dict: A dictionary containing 'total_found', 'total_mapped', and 'total_imported'.
    """
    client = SubsonicClient(navidrome_url, "Navidrome", client_name="ListenBrainz")
    mapper = MBIDMapper()
    subsonic_response = client.request(
        "getStarred", {"username": username, "md5_auth_token": auth_token, "salt": salt},
        timeout=30, user_id=user_id,
    )

    # Navidrome might return starred tracks under starred2 or starred
    starred_data = subsonic_response.get("starred2") or subsonic_response.get("starred") or {}
    songs = starred_data.get("song", [])
        
    total_found = len(songs)
    total_mapped = 0
    total_imported = 0
    feedback_to_insert = []
    
    for song in songs:
        artist = song.get("artist")
        title = song.get("title")
        album = song.get("album")
        starred_date = song.get("starred")
        # Navidrome (via OpenSubsonic) exposes the recording MBID directly when
        # the file is properly tagged with Picard. Prefer that over a fuzzy
        # text-based lookup to avoid false matches.
        navidrome_mbid = song.get("musicBrainzId")

        if not artist or not title:
            continue

        if navidrome_mbid:
            recording_mbid = navidrome_mbid
            total_mapped += 1
        else:
            try:
                match = mapper.search(artist, title, album)
            except TypesenseUnavailable:
                raise
            except Exception:
                current_app.logger.warning(f"MBIDMapper failed for '{artist} - {title}', skipping.")
                continue

            if match and match['match_type'] in (MATCH_TYPE_MED_QUALITY, MATCH_TYPE_HIGH_QUALITY, MATCH_TYPE_EXACT_MATCH):
                recording_mbid = match['recording_mbid']
                total_mapped += 1
            else:
                continue

        try:
            if starred_date:
                dt = datetime.fromisoformat(starred_date.replace("Z", "+00:00"))
                timestamp = int(dt.timestamp())
            else:
                timestamp = int(datetime.now().timestamp())
        except (ValueError, TypeError):
            timestamp = int(datetime.now().timestamp())

        feedback_to_insert.append((timestamp, recording_mbid))
            
    if feedback_to_insert:
        db_feedback.bulk_insert_loved_tracks(db_conn, user_id, feedback_to_insert)
        total_imported = len(feedback_to_insert)
        
    return {
        "total_found": total_found,
        "total_mapped": total_mapped,
        "total_imported": total_imported
    }
