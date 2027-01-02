import hashlib
import json
import time
from typing import Optional
from datetime import datetime
from cryptography.fernet import Fernet

import requests
from flask import current_app

from listenbrainz.db import navidrome as db_navidrome
from listenbrainz.webserver import db_conn
import listenbrainz.db.feedback as db_feedback
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError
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
        salt = str(int(time.time() * 1000))
        raw_token = password + salt
        token = hashlib.md5(raw_token.encode("utf-8")).hexdigest()
        return token, salt

    @staticmethod
    def _parse_subsonic_response(response: requests.Response) -> dict:
        """Parse a Subsonic API response and raise ExternalServiceError if it reports a failure.

        Returns: the contents of the "subsonic-response" element
        """
        try:
            data = response.json()
        except (ValueError, requests.exceptions.JSONDecodeError) as e:
            current_app.logger.error(f"Failed to parse Navidrome JSON response. Response text: {response.text[:1000]}")
            raise ExternalServiceError(f"Could not parse server response as JSON: {str(e)}")

        if "subsonic-response" not in data:
            raise ExternalServiceError("Invalid response from Navidrome server: %s" % json.dumps(data))

        subsonic_response = data["subsonic-response"]
        if subsonic_response.get("status") != "ok":
            error = subsonic_response.get("error", {})
            error_message = error.get("message", "Authentication failed")
            raise ExternalServiceError(error_message)

        return subsonic_response

    def authenticate(self, host_url: str, username: str, password: str) -> str:
        """Test provided credentials with Navidrome using Subsonic API and return
           the encrypted password if valid."""
        try:
            token, salt = self.generate_token(password)

            # Test authentication with a ping request
            base_url = host_url.rstrip('/')
            ping_url = f"{base_url}/rest/ping"
            params = {
                "u": username,
                "t": token,
                "s": salt,
                "v": "1.16.0",
                "c": "ListenBrainz",
                "f": "json"
            }

            response = requests.get(ping_url, params=params, timeout=10)
            response.raise_for_status()
            self._parse_subsonic_response(response)

            return self._encrypt_password(password)
        except ExternalServiceError:
            raise
        except requests.exceptions.RequestException as e:
            raise ExternalServiceAPIError(f"Unable to connect to server: {str(e)}")
        except Exception as e:
            raise ExternalServiceError(f"Authentication error: {str(e)}")

    def authenticate_api_key(self, host_url: str, api_key: str) -> tuple[str, str]:
        """Test an OpenSubsonic API key with Navidrome and return the encrypted API key
           and the username the key belongs to, if valid.

           Uses the tokenInfo endpoint of the OpenSubsonic apiKeyAuthentication extension
           (Navidrome 0.65.0+): https://opensubsonic.github.io/docs/extensions/apikeyauth/
        """
        try:
            base_url = host_url.rstrip('/')
            token_info_url = f"{base_url}/rest/tokenInfo"
            # With an API key, the u, t, s and p parameters must not be sent
            params = {
                "apiKey": api_key,
                "v": "1.16.1",
                "c": "ListenBrainz",
                "f": "json"
            }

            response = requests.get(token_info_url, params=params, timeout=10)
            if response.status_code == 404:
                raise ExternalServiceError(
                    "This server does not support API keys. API keys need Navidrome 0.65.0 or newer."
                )
            response.raise_for_status()
            subsonic_response = self._parse_subsonic_response(response)

            username = subsonic_response.get("tokenInfo", {}).get("username")
            if not username:
                raise ExternalServiceError("Navidrome server did not return the username for this API key")

            return self._encrypt_password(api_key), username
        except ExternalServiceError:
            raise
        except requests.exceptions.RequestException as e:
            raise ExternalServiceAPIError(f"Unable to connect to server: {str(e)}")
        except Exception as e:
            raise ExternalServiceError(f"Authentication error: {str(e)}")

    def connect_user(self, user_id: int, host_url: str, username: Optional[str] = None,
                     password: Optional[str] = None, api_key: Optional[str] = None) -> int:
        """Connect a user to Navidrome (one connection per user).

        Either an API key, or a username and password, must be given. With an API key,
        the username is read from the Navidrome server.
        """
        try:
            normalized_host_url = host_url.rstrip('/')
            if api_key:
                encrypted_api_key, username = self.authenticate_api_key(normalized_host_url, api_key)
                encrypted_password = None
            elif username and password:
                encrypted_password = self.authenticate(normalized_host_url, username, password)
                encrypted_api_key = None
            else:
                raise ExternalServiceError("Either an API key, or a username and password, are required")

            token_id = db_navidrome.save_user_token(
                db_conn,
                user_id=user_id,
                host_url=normalized_host_url,
                username=username,
                encrypted_password=encrypted_password,
                encrypted_api_key=encrypted_api_key,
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

        For a connection made with an API key, api_key is set and md5_auth_token and salt are None.
        For a connection made with a password, md5_auth_token and salt are set and api_key is None.

        Args:
            user_id: the ListenBrainz row ID of the user, for logging
            connection: a dict with the connection's encrypted_password or encrypted_api_key,
                username and host_url
            include_token: whether to decrypt the credentials and generate a fresh token and salt
        """
        try:
            uses_api_key = bool(connection.get("encrypted_api_key"))
            token, salt, api_key = None, None, None
            if include_token:
                if uses_api_key:
                    api_key = self._decrypt_password(connection["encrypted_api_key"])
                else:
                    password = self._decrypt_password(connection["encrypted_password"])
                    token, salt = self.generate_token(password)

            instance_url = connection["host_url"].rstrip('/')

            return {
                "md5_auth_token": token,
                "salt": salt,
                "api_key": api_key,
                "auth_method": "api_key" if uses_api_key else "password",
                "instance_url": instance_url,
                "username": connection["username"],
            }
        except Exception as e:
            current_app.logger.error(f"Failed to generate auth params for user {user_id}: {str(e)}")
            return None

    @staticmethod
    def get_subsonic_auth_query_params(nav_user: dict) -> dict[str, str]:
        """Build the Subsonic API authentication query parameters for a user returned by get_user.

        An API key is sent as apiKey on its own, because OpenSubsonic servers reject requests
        that mix it with the u/t/s parameters.
        """
        if nav_user.get("api_key"):
            return {"apiKey": nav_user["api_key"]}
        return {
            "u": nav_user["username"],
            "t": nav_user["md5_auth_token"],
            "s": nav_user["salt"],
        }

    def remove_user(self, user_id: int):
        """Remove user's Navidrome connection (same as Funkwhale)"""
        try:
            db_navidrome.delete_user_token(db_conn, user_id)
        except Exception as e:
            current_app.logger.error(f"Failed to remove Navidrome token for user {user_id}: {str(e)}")
            raise


def import_starred_tracks(user_id, navidrome_url, auth_params):
    """
    Import starred songs from Navidrome.
    
    Args:
        user_id (int): The ListenBrainz user ID.
        navidrome_url (str): The Navidrome server URL.
        auth_params (dict): The Subsonic authentication query parameters, from
            NavidromeService.get_subsonic_auth_query_params (either u/t/s or apiKey).
        
    Returns:
        dict: A dictionary containing 'total_found', 'total_mapped', and 'total_imported'.
    """
    mapper = MBIDMapper()
    
    # Subsonic API parameters
    params = {
        **auth_params,
        'v': '1.16.1',
        'c': 'ListenBrainz',
        'f': 'json'
    }
    
    api_url = f"{navidrome_url.rstrip('/')}/rest/getStarred"
    
    try:
        response = requests.get(api_url, params=params, timeout=30)
        response.raise_for_status()
    except requests.exceptions.ConnectionError:
        raise ExternalServiceError(f"Failed to connect to the Navidrome server at {navidrome_url}. Please ensure it is running and accessible over the internet.")
    except requests.exceptions.Timeout:
        raise ExternalServiceError(f"Connection to Navidrome server timed out.")
    except requests.RequestException as e:
        raise ExternalServiceError(f"Failed to fetch starred songs from Navidrome: {str(e)}")
        
    data = response.json()
    subsonic_response = data.get("subsonic-response", {})
    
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
