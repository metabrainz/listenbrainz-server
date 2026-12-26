import base64
import json
import os
import secrets
from datetime import datetime
from typing import Any

from flask import Blueprint, render_template, request, url_for, \
    redirect, current_app, jsonify, session
from flask_login import current_user, login_required
from werkzeug.exceptions import NotFound, BadRequest
import requests
from requests.adapters import HTTPAdapter, Retry

import listenbrainz.db.user as db_user
import listenbrainz.db.user_setting as db_usersetting
from data.model.external_service import ExternalServiceType
from listenbrainz.background.background_tasks import add_task
from listenbrainz.db.exceptions import DatabaseException
from listenbrainz.db.missing_musicbrainz_data import get_user_missing_musicbrainz_data
from listenbrainz.domain.apple import AppleService
from listenbrainz.domain.critiquebrainz import CritiqueBrainzService, CRITIQUEBRAINZ_SCOPES
from listenbrainz.domain import external_connect
from listenbrainz.domain.external_service import ExternalService, ExternalServiceInvalidGrantError, ExternalServiceError, ExternalServiceAPIError
from listenbrainz.domain.lastfm import LastfmService
from listenbrainz.domain.librefm import LibrefmService
from listenbrainz.domain.musicbrainz import MusicBrainzService
from listenbrainz.domain.qobuz import QobuzService
from listenbrainz.domain.soundcloud import SoundCloudService
from listenbrainz.domain.spotify import SpotifyService, SPOTIFY_LISTEN_PERMISSIONS, SPOTIFY_IMPORT_PERMISSIONS
from listenbrainz.webserver import db_conn, listens_conn
from listenbrainz.webserver.decorators import web_listenstore_needed
from listenbrainz.webserver.errors import APIServiceUnavailable, APINotFound, APIForbidden, APIInternalServerError, \
    APIBadRequest, APIUnauthorized
from listenbrainz.webserver.login import api_login_required
from listenbrainz.webserver.utils import CONNECT_SERVICES_WITHOUT_EMAIL_ERROR
from listenbrainz.domain.funkwhale import FunkwhaleService
from listenbrainz.domain.navidrome import NavidromeService
from listenbrainz.db import funkwhale as db_funkwhale



def validate_funkwhale_url(url: str) -> str:
    """Validate of Funkwhale server URL.
    
    Args:
        url: The URL to validate
        
    Returns:
        The normalized URL
        
    Raises:
        APIBadRequest: If the URL is invalid
    """
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            raise APIBadRequest("Invalid Funkwhale server URL. Must include scheme (http:// or https://) and hostname.")
        
        # Allow HTTP for localhost and development environments
        if parsed.scheme != 'https' and not (parsed.netloc.startswith('localhost') or parsed.netloc.startswith('127.0.0.1')):
            raise APIBadRequest("Funkwhale server URL must use HTTPS unless it's localhost")
            
        # Normalize the URL
        normalized = f"{parsed.scheme}://{parsed.netloc}"
        return normalized.rstrip('/')
    except Exception as e:
        raise APIBadRequest(f"Invalid Funkwhale server URL: {str(e)}")


settings_bp = Blueprint("settings", __name__)


def _user_has_verified_email(user: dict[str, Any] | None) -> bool:
    if not current_app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"]:
        return True
    return bool(user and user["email"])


def _user_id_has_verified_email(user_id: int) -> bool:
    return _user_has_verified_email(db_user.get(db_conn, user_id, fetch_email=True))


def _current_user_has_verified_email() -> bool:
    return _user_id_has_verified_email(current_user.id)


def _require_current_user_verified_email() -> None:
    if not _current_user_has_verified_email():
        raise APIUnauthorized(CONNECT_SERVICES_WITHOUT_EMAIL_ERROR)


def _start_service_authorization(service: ExternalService, permissions) -> str:
    """ Start authorizing a music service from the ListenBrainz settings page.

    Generates the OAuth state protecting the authorization request, stores it in the
    session so that the callback can verify it and returns the url of the music service
    the user has to be sent to.
    """
    state = base64.b64encode(os.urandom(32)).decode("utf-8")
    session[external_connect.settings_oauth_state_key(service.service.value)] = state
    # this authorization was not started by a third party application, make sure the user
    # is not sent to one that they abandoned earlier
    session.pop(external_connect.SESSION_KEY, None)
    return external_connect.build_authorize_url(service, permissions, state)


def _return_to_client(connect_request, error: str | None = None, error_description: str | None = None):
    """ Send the user back to the third party application that started the flow. """
    return redirect(external_connect.finish_request(connect_request, error, error_description))


@settings_bp.post("/resettoken/")
@api_login_required
def reset_token():
    try:
        db_user.update_token(db_conn, current_user.id)
        return jsonify({"success": True})
    except DatabaseException:
        raise APIInternalServerError("Something went wrong! Unable to reset token right now.")


@settings_bp.post("/select_timezone/")
@api_login_required
def select_timezone():
    pg_timezones = db_usersetting.get_pg_timezone(db_conn)
    user_settings = db_usersetting.get(db_conn, current_user.id)
    user_timezone = user_settings['timezone_name']
    data = {
        "pg_timezones": pg_timezones,
        "user_timezone": user_timezone,
    }
    return jsonify(data)


@settings_bp.post("/troi/")
@login_required
def set_troi_prefs():
    current_troi_prefs = db_usersetting.get_troi_prefs(db_conn, current_user.id)
    data = {
        "troi_prefs": current_troi_prefs,
    }
    return jsonify(data)


@settings_bp.post("/import/")
@api_login_required
def import_data():
    """ Displays the import page to user, giving various options """
    user_has_email = _current_user_has_verified_email()

    pg_timezones = db_usersetting.get_pg_timezone(db_conn)
    user_settings = db_usersetting.get(db_conn, current_user.id)
    user_timezone = user_settings['timezone_name']

    data = {
        "user_has_email": user_has_email,
        "pg_timezones": pg_timezones,
        "user_timezone": user_timezone,
    }

    return jsonify(data)


@settings_bp.post('/delete/')
@api_login_required
@web_listenstore_needed
def delete():
    """ Delete currently logged-in user from ListenBrainz.

    If POST request, this view checks for the correct authorization token and
    deletes the user. If deletion is successful, redirects to home page, else
    flashes an error and redirects to user's info page.

    If GET request, this view renders a page asking the user to confirm
    that they wish to delete their ListenBrainz account.
    """
    try:
        add_task(current_user.id, "delete_user")
        return jsonify({"success": True})
    except Exception:
        current_app.logger.error('Error while deleting user: %s', current_user.musicbrainz_id, exc_info=True)
        raise APIInternalServerError(f'Error while deleting user {current_user.musicbrainz_id}, please try again later.')


@settings_bp.post('/delete-listens/')
@api_login_required
@web_listenstore_needed
def delete_listens():
    """ Delete all the listens for the currently logged-in user from ListenBrainz.

    If POST request, this view checks for the correct authorization token and
    deletes the listens. If deletion is successful, redirects to user's profile page,
    else flashes an error and redirects to user's info page.

    If GET request, this view renders a page asking the user to confirm that they
    wish to delete their listens.
    """
    try:
        add_task(current_user.id, "delete_listens")
        return jsonify({"success": True})
    except Exception:
        current_app.logger.error('Error while deleting listens for user: %s', current_user.musicbrainz_id, exc_info=True)
        raise APIInternalServerError(f"Error while deleting listens for user: {current_user.musicbrainz_id}")


def _get_service_or_raise_404(name: str, include_mb=False, exclude_apple=False, exclude_navidrome=False,
                              exclude_qobuz=False) -> ExternalService:
    """Returns the music service for the given name and raise 404 if
    service is not found

    Args:
        name (str): Name of the service
    """
    try:
        service = ExternalServiceType[name.upper()]
        if service == ExternalServiceType.SPOTIFY:
            return SpotifyService()
        elif service == ExternalServiceType.CRITIQUEBRAINZ:
            return CritiqueBrainzService()
        elif service == ExternalServiceType.SOUNDCLOUD:
            return SoundCloudService()
        elif service == ExternalServiceType.LASTFM:
            return LastfmService()
        elif service == ExternalServiceType.LIBREFM:
            return LibrefmService()
        elif not exclude_apple and service == ExternalServiceType.APPLE:
            return AppleService()
        elif include_mb and service == ExternalServiceType.MUSICBRAINZ:
            return MusicBrainzService()
        elif service == ExternalServiceType.FUNKWHALE:
            return FunkwhaleService()
        elif not exclude_navidrome and service == ExternalServiceType.NAVIDROME:
            return NavidromeService()
        elif not exclude_qobuz and service == ExternalServiceType.QOBUZ:
            return QobuzService()
    except KeyError:
        raise NotFound("Service %s is invalid." % (name,))


@settings_bp.post('/music-services/details/')
@api_login_required
def music_services_details():
    spotify_service = SpotifyService()
    spotify_user = spotify_service.get_user(current_user.id)

    if spotify_user:
        permissions = set(spotify_user["scopes"])
        if permissions == SPOTIFY_IMPORT_PERMISSIONS:
            current_spotify_permissions = "import"
        elif permissions == SPOTIFY_LISTEN_PERMISSIONS:
            current_spotify_permissions = "listen"
        else:
            current_spotify_permissions = "both"
    else:
        current_spotify_permissions = "disable"

    critiquebrainz_service = CritiqueBrainzService()
    critiquebrainz_user = critiquebrainz_service.get_user(current_user.id)
    current_critiquebrainz_permissions = "review" if critiquebrainz_user else "disable"

    soundcloud_service = SoundCloudService()
    soundcloud_user = soundcloud_service.get_user(current_user.id)
    current_soundcloud_permissions = "listen" if soundcloud_user else "disable"

    apple_service = AppleService()
    apple_user = apple_service.get_user(current_user.id)
    current_apple_permissions = "listen" if apple_user and apple_user["refresh_token"] else "disable"

    lastfm_service = LastfmService()
    lastfm_user = lastfm_service.get_user(current_user.id)
    current_lastfm_permissions = "import" if lastfm_user else "disable"

    funkwhale_tokens = db_funkwhale.get_all_user_tokens(db_conn, current_user.id)
    funkwhale_host_urls = [token["host_url"] for token in funkwhale_tokens]
    current_funkwhale_permission = "listen" if funkwhale_tokens else "disable"

    librefm_service = LibrefmService()
    librefm_user = librefm_service.get_user(current_user.id)
    current_librefm_permissions = "import" if librefm_user else "disable"

    navidrome_service = NavidromeService()
    navidrome_connection = navidrome_service.get_user(current_user.id, include_token=False)
    current_navidrome_permissions = "listen" if navidrome_connection else "disable"

    qobuz_service = QobuzService()
    qobuz_user = qobuz_service.get_user(current_user.id)
    current_qobuz_permissions = "listen" if qobuz_user else "disable"

    data: dict[str, Any] = {
        "user_has_email": _current_user_has_verified_email(),
        "current_spotify_permissions": current_spotify_permissions,
        "current_critiquebrainz_permissions": current_critiquebrainz_permissions,
        "current_soundcloud_permissions": current_soundcloud_permissions,
        "current_apple_permissions": current_apple_permissions,
        "current_lastfm_permissions": current_lastfm_permissions,
        "current_funkwhale_permission": current_funkwhale_permission,
        "funkwhale_host_urls": funkwhale_host_urls,
        "current_navidrome_permissions": current_navidrome_permissions,
        "current_qobuz_permissions": current_qobuz_permissions,
        "qobuz_available": qobuz_service.is_configured(),
        "qobuz_oauth_available": qobuz_service.is_oauth_configured(),
        "current_librefm_permissions": current_librefm_permissions,
    }
    if lastfm_user:
        data["current_lastfm_settings"] = {
            "external_user_id": lastfm_user["external_user_id"],
            "latest_listened_at": lastfm_user["latest_listened_at"],
        }
    if librefm_user:
        data["current_librefm_settings"] = {
            "external_user_id": librefm_user["external_user_id"],
            "latest_listened_at": librefm_user["latest_listened_at"],
        }
    if navidrome_connection:
        data["current_navidrome_settings"] = {
            "instance_url": navidrome_connection["instance_url"],
            "username": navidrome_connection["username"],
        }

    return jsonify(data)


QOBUZ_OAUTH_STATE_SESSION_KEY = "qobuz_oauth_state"


@settings_bp.get('/music-services/qobuz/callback/')
@login_required
def music_services_qobuz_callback():
    """ Finish the Qobuz OAuth flow started from the music services settings page.

    Qobuz has no state parameter of its own, the state was put in the query string of the redirect url
    and must come back unchanged, otherwise anyone could have their own Qobuz account connected to whoever
    opens the callback.
    """
    details_url_args = {"path": "music-services/details", "_anchor": "qobuz"}
    expected_state = session.pop(QOBUZ_OAUTH_STATE_SESSION_KEY, None)
    if not expected_state or not secrets.compare_digest(request.args.get("state") or "", expected_state):
        current_app.logger.error("Qobuz OAuth state mismatch for user %s", current_user.id)
        return redirect(url_for("settings.index", qobuz_error="Qobuz authorization failed: invalid state",
                                **details_url_args))

    if not _user_id_has_verified_email(current_user.id):
        return redirect(url_for("settings.index", path="music-services/details", email_required="1"))

    code = request.args.get("code_autorisation")
    if not code:
        return redirect(url_for("settings.index", qobuz_error="Qobuz authorization was denied",
                                **details_url_args))

    try:
        QobuzService().connect_user_with_code(current_user.id, code)
    except ExternalServiceError:
        current_app.logger.error("Unable to finish Qobuz authorization for user %s", current_user.id, exc_info=True)
        return redirect(url_for("settings.index", qobuz_error="Qobuz authorization failed, please try again",
                                **details_url_args))
    return redirect(url_for("settings.index", qobuz_success="Successfully connected to Qobuz", **details_url_args))


@settings_bp.get('/music-services/<service_name>/callback/')
def music_services_callback(service_name: str):
    service = _get_service_or_raise_404(service_name, exclude_apple=True, exclude_navidrome=True, exclude_qobuz=True)

    # if a third party application started this authorization, the user is sent back to it
    # instead of to the ListenBrainz settings page once we are done here. Merely finding the
    # request must not consume it: first the callback has to prove it knows the OAuth state.
    connect_request = external_connect.get_request(service_name)

    # a request started by a third party application carries the user it was authorized for,
    # those users are not logged in to ListenBrainz and must not become logged in either
    if connect_request is not None:
        user_id = connect_request.user_id
    elif current_user.is_authenticated:
        user_id = current_user.id
    else:
        return current_app.login_manager.unauthorized()

    # Preserve the settings-page behavior for logged-in users. External-connect callbacks
    # defer this check until after state validation so an untrusted callback cannot consume
    # their pending request.
    if connect_request is None and not _user_id_has_verified_email(user_id):
        return redirect(url_for("settings.index", path="music-services/details", email_required="1"))

    # Funkwhale has a separate, instance-specific OAuth flow and cannot be started through
    # external connect. Keep its existing state and callback handling independent.
    if isinstance(service, FunkwhaleService):
        error = request.args.get("error")
        if error:
            return redirect(url_for(
                "settings.index",
                path="music-services/details",
                service_error=f"{service_name.capitalize()} authorization was denied"
            ))

        code = request.args.get("code")
        if not code:
            raise BadRequest("missing code")

        state = request.args.get("state")
        if not state:
            current_app.logger.error("No state parameter in callback")
            return redirect(url_for(
                "settings.index", path="music-services/details", _anchor="funkwhale",
                error="Missing state parameter"
            ))
        
        stored_state = session.get("state")
        if not stored_state or state != stored_state:
            current_app.logger.error("Invalid state parameter. Expected: %s, Got: %s", stored_state, state)
            return redirect(url_for(
                "settings.index", path="music-services/details", _anchor="funkwhale", error="Invalid state parameter"
            ))

        host_url = session.get("funkwhale_host_url")
        if not host_url:
            current_app.logger.error("No host URL in session")
            return redirect(url_for(
                "settings.index", path="music-services/details", _anchor="funkwhale",
                error="No host URL found in session"
            ))

        try:
            token = service.fetch_access_token(code)
            server = db_funkwhale.get_server_by_host_url(db_conn, host_url)
            if not server:
                raise Exception("No Funkwhale server found for host_url")
            service.add_new_user(user_id, server['id'], token)

            return redirect(url_for("settings.index", path="music-services/details", _anchor="funkwhale",
                                    success="Successfully connected to Funkwhale"))
        except Exception as e:
            current_app.logger.error("Error in FunkwhaleService: %s", str(e), exc_info=True)
            return redirect(url_for("settings.index", path="music-services/details", _anchor="funkwhale",
                                    error=f"Failed to connect to Funkwhale: {str(e)}"))
        finally:
            session.pop("state", None)
            session.pop("funkwhale_host_url", None)
            session.pop("funkwhale_user_id", None)

    # Historically an otherwise empty settings callback is a bad request. There is no
    # pending partner request to protect in this branch.
    if connect_request is None and not request.args.get("error") and not request.args.get("code"):
        raise BadRequest("missing code")

    # the state is created either by the settings page or by the third party application
    # flow, in both cases the music service must hand it back to us unchanged. A missing
    # state is a failure too, otherwise anyone could hand us an authorization code of their
    # own and have the account it belongs to connected to whoever opens the callback.
    expected_state = connect_request.oauth_state if connect_request is not None \
        else session.get(external_connect.settings_oauth_state_key(service_name))
    if not expected_state or not secrets.compare_digest(request.args.get("state") or "", expected_state):
        current_app.logger.error("%s OAuth state mismatch for user %s", service_name, user_id)
        if connect_request is not None:
            # not the result of the flow, the genuine callback may still arrive
            return redirect(external_connect.build_return_url(
                connect_request, external_connect.ERROR_INVALID_REQUEST,
                f"{service_name.capitalize()} authorization failed: invalid state"
            ))
        if isinstance(service, SoundCloudService):
            return redirect(url_for(
                "settings.index",
                path="music-services/details",
                soundcloud_error="SoundCloud authorization failed: invalid state"
            ))
        # without this the user is dropped back on the settings page with the service simply
        # not connected and no explanation, which is what happens whenever two authorizations
        # are started at the same time or the first one is finished twice
        return redirect(url_for(
            "settings.index",
            path="music-services/details",
            service_error=f"{service_name.capitalize()} authorization failed: invalid state, please try again"
        ))

    # State has been validated, so this callback is now authoritative and the pending
    # authorization can be consumed. Invalid callbacks above deliberately leave all of the
    # session material intact for the genuine callback.
    if connect_request is not None:
        external_connect.pop_request(service_name)
    else:
        session.pop(external_connect.settings_oauth_state_key(service_name), None)

    if connect_request is not None and connect_request.has_expired():
        session.pop("soundcloud_code_verifier", None)
        return _return_to_client(
            connect_request, external_connect.ERROR_EXPIRED_REQUEST,
            "The authorization took too long to complete, please try again."
        )

    if (connect_request is not None and current_user.is_authenticated
            and current_user.id != connect_request.user_id):
        # the user switched accounts halfway through, we have no idea which of the two
        # this authorization is for anymore
        current_app.logger.error("%s callback for user %s does not match the pending request for user %s",
                                 service_name, current_user.id, connect_request.user_id)
        session.pop("soundcloud_code_verifier", None)
        return _return_to_client(
            connect_request, external_connect.ERROR_INVALID_REQUEST,
            "The authorization does not belong to the current ListenBrainz user"
        )

    if not _user_id_has_verified_email(user_id):
        session.pop("soundcloud_code_verifier", None)
        if connect_request is not None:
            return _return_to_client(
                connect_request, external_connect.ERROR_EMAIL_REQUIRED, CONNECT_SERVICES_WITHOUT_EMAIL_ERROR
            )
        return redirect(url_for("settings.index", path="music-services/details", email_required="1"))

    error = request.args.get("error")
    if error:
        session.pop("soundcloud_code_verifier", None)
        if connect_request is not None:
            if error == "access_denied":
                partner_error = external_connect.ERROR_ACCESS_DENIED
                description = f"{service_name.capitalize()} authorization was denied"
            else:
                # the music service refused for a reason of its own, telling the partner
                # application the user declined would be a lie
                partner_error = external_connect.ERROR_SERVER_ERROR
                description = f"{service_name.capitalize()} authorization failed: {error}"
            return _return_to_client(connect_request, partner_error, description)
        if isinstance(service, SoundCloudService):
            return redirect(url_for(
                "settings.index",
                path="music-services/details",
                soundcloud_error="SoundCloud authorization was denied"
            ))
        return redirect(url_for(
            "settings.index",
            path="music-services/details",
            service_error=f"{service_name.capitalize()} authorization was denied"
        ))

    code = request.args.get("code")
    if not code:
        session.pop("soundcloud_code_verifier", None)
        if connect_request is not None:
            return _return_to_client(
                connect_request, external_connect.ERROR_INVALID_REQUEST,
                f"{service_name.capitalize()} did not return an authorization code"
            )
        raise BadRequest("missing code")

    try:
        if isinstance(service, SoundCloudService):
            code_verifier = session.pop("soundcloud_code_verifier", None)
            if not code_verifier:
                current_app.logger.error("SoundCloud PKCE code verifier missing from session for user %s",
                                         user_id)
                if connect_request is not None:
                    return _return_to_client(
                        connect_request, external_connect.ERROR_SERVER_ERROR,
                        "SoundCloud authorization failed: please try again"
                    )
                return redirect(url_for(
                    "settings.index",
                    path="music-services/details",
                    soundcloud_error="SoundCloud authorization failed: please try again"
                ))
            token = service.fetch_access_token(code, code_verifier=code_verifier)
        else:
            token = service.fetch_access_token(code)

        if connect_request is not None:
            connectable = external_connect.get_connectable_service(connect_request.service)
            permissions = connectable.permissions[connect_request.permission]
            existing_user = service.get_user(user_id)
            if existing_user and not set(existing_user.get("scopes") or []) >= permissions:
                # The replacement token has now been exchanged successfully. Remove the old
                # connection only at this point so abandoning, denying or failing the OAuth
                # flow cannot disconnect an otherwise working account. Removal is still
                # needed before saving a narrower token so its listens importer is dropped.
                service.remove_user(user_id)

        service.add_new_user(user_id, token)
    except Exception:
        current_app.logger.error("%s token exchange failed for user %s", service_name, user_id, exc_info=True)
        if connect_request is not None:
            return _return_to_client(
                connect_request, external_connect.ERROR_SERVER_ERROR,
                f"{service_name.capitalize()} authorization failed: could not exchange token"
            )
        if isinstance(service, SoundCloudService):
            return redirect(url_for(
                "settings.index",
                path="music-services/details",
                soundcloud_error="SoundCloud authorization failed: could not exchange token"
            ))
        raise

    if connect_request is not None:
        return _return_to_client(connect_request)
    return redirect(url_for("settings.index", path="music-services/details"))


@settings_bp.post('/music-services/<service_name>/refresh/')
@api_login_required
def refresh_service_token(service_name: str):
    service = _get_service_or_raise_404(service_name, include_mb=True, exclude_apple=True, exclude_navidrome=True,
                                        exclude_qobuz=True)

    if isinstance(service, FunkwhaleService):
        data = request.get_json() or {}
        host_url = data.get('host_url')
        if not host_url:
            raise APIBadRequest("Missing host_url parameter for Funkwhale token refresh")

        host_url = validate_funkwhale_url(host_url)
        user = service.get_user(current_user.id, host_url)
        if not user:
            raise APINotFound("User has not authenticated to Funkwhale at %s" % host_url)

        if service.user_oauth_token_has_expired(user):
            try:
                user = service.refresh_access_token(
                    current_user.id,
                    user,
                    user['refresh_token']
                )
            except ExternalServiceInvalidGrantError:
                current_app.logger.warning(
                    f"User {current_user.id} has revoked authorization to Funkwhale at {host_url}")
                raise APIForbidden("User has revoked authorization to Funkwhale")
            except Exception as e:
                current_app.logger.error(f"Funkwhale service error for user {current_user.id} at {host_url}: {e}", exc_info=True)
                raise APIServiceUnavailable("Cannot refresh Funkwhale token right now")
    else:
        user = service.get_user(current_user.id)
        if not user:
            raise APINotFound("User has not authenticated to %s" % service_name.capitalize())

        if service.user_oauth_token_has_expired(user):
            try:
                user = service.refresh_access_token(current_user.id, user["refresh_token"])
            except ExternalServiceInvalidGrantError:
                raise APIForbidden("User has revoked authorization to %s" % service_name.capitalize())
            except Exception:
                current_app.logger.error(f"Unable to refresh {service_name.capitalize()} token:", exc_info=True)
                raise APIServiceUnavailable("Cannot refresh %s token right now" % service_name.capitalize())

    return jsonify({"access_token": user["access_token"]})


@settings_bp.post('/music-services/<service_name>/connect/')
@api_login_required
def music_services_connect(service_name: str):
    """ Connect last.fm/libre.fm/funkwhale account to ListenBrainz user. """
    _require_current_user_verified_email()

    if service_name.lower() == "funkwhale":
        data = request.get_json() or {}
        host_url = data.get("host_url")
        if not host_url:
            raise APIBadRequest("Missing 'host_url' in request body for Funkwhale connect.")

        try:
            host_url = validate_funkwhale_url(host_url)
        except Exception as e:
            raise APIBadRequest(str(e))

        state = base64.b64encode(os.urandom(32)).decode('utf-8')
        session["state"] = state
        session['funkwhale_host_url'] = host_url

        try:
            service = FunkwhaleService()
            scopes = ['read']
            auth_url = service.get_authorize_url(host_url, scopes, state)
        except Exception as e:
            current_app.logger.error("Failed to get authorization URL: %s", str(e), exc_info=True)
            raise APIInternalServerError(f"Failed to connect to Funkwhale server: {str(e)}")

        return jsonify({"url": auth_url})

    if service_name.lower() == "navidrome":
        data = request.get_json() or {}
        host_url = data.get("host_url")
        username = data.get("username") 
        password = data.get("password")

        if not all([host_url, username, password]):
            raise APIBadRequest("Missing 'host_url', 'username', or 'password' for Navidrome connect.")

        if not (host_url.startswith("http://") or host_url.startswith("https://")):
            raise APIBadRequest(f"Invalid host_url '{host_url}' for Navidrome connect.")

        try:
            service = NavidromeService()
            service.connect_user(current_user.id, host_url, username, password)
            return jsonify({})
        except (ExternalServiceError, ExternalServiceAPIError) as e:
            raise APIBadRequest(str(e))
        except Exception as e:
            current_app.logger.error("Unexpected error during Navidrome connection for user %s: %s", current_user.id, str(e), exc_info=True)
            raise APIBadRequest("An unexpected error occurred while connecting to Navidrome")
    
    if service_name.lower() == "qobuz":
        data = request.get_json(silent=True) or {}
        email = data.get("email")
        password = data.get("password")
        if not email or not password:
            raise APIBadRequest("Missing 'email' or 'password' for Qobuz connect.")

        service = QobuzService()
        if not service.is_configured():
            raise APIServiceUnavailable("Qobuz is not configured on this server.")
        try:
            service.connect_user(current_user.id, email, password)
        except ExternalServiceInvalidGrantError:
            raise APIBadRequest("Invalid Qobuz email or password.")
        except ExternalServiceAPIError as e:
            current_app.logger.error("Qobuz API error while connecting user %s: %s", current_user.id, str(e))
            raise APIServiceUnavailable("Could not reach Qobuz, please try again later.")
        except ExternalServiceError as e:
            raise APIBadRequest(str(e))
        return jsonify({"success": True})

    if service_name.lower() not in {"lastfm", "librefm"}:
        raise APINotFound("Service %s is invalid." % (service_name,))

    data = request.json

    if "external_user_id" not in data:
        raise APIBadRequest("Missing 'external_user_id' in request.")

    latest_listened_at = None
    if data.get("latest_listened_at") is not None:
        try:
            latest_listened_at = datetime.fromisoformat(data["latest_listened_at"])
        except (ValueError, TypeError):
            raise APIBadRequest(f"Value of latest_listened_at '{data['latest_listened_at']} is invalid.")

    service = _get_service_or_raise_404(service_name)
    if service_name.lower() == "lastfm":
        api_key = current_app.config["LASTFM_API_KEY"]
        api_base_url = current_app.config["LASTFM_API_URL"]
    else:
        api_key = current_app.config["LIBREFM_API_KEY"]
        api_base_url = current_app.config["LIBREFM_API_URL"]

    requests_session = requests.Session()
    requests_session.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=1, allowed_methods=["GET"])))

    params = {
        "method": "user.getrecenttracks",
        "user": data['external_user_id'],
        "format": "json",
        "api_key": api_key,
        "limit": 1,
    }
    if latest_listened_at:
        params["from"] = int(latest_listened_at.timestamp())
    response = requests_session.get(api_base_url, params=params)
    if response.status_code == 404:
        raise APINotFound(f"User with username '{data['external_user_id']}' not found for service {service_name.capitalize()}.")
    
    response_data = response.json()
    if response.status_code != 200:
        if service_name.lower() == "lastfm" and "error" in response_data and response_data.get("error") == 17:
            raise APIUnauthorized(
                "Please disable privacy mode in the settings of your Last.fm account to allow importing listens."
            )
        raise APIServiceUnavailable(f"Error from the {service_name.capitalize()} API while verifying user: {response.text}")

    service.add_new_user(current_user.id, {
        "external_user_id": data["external_user_id"],
        "latest_listened_at": latest_listened_at,
    })

    total_listens = 0
    if service.service == ExternalServiceType.LASTFM:
        try:
            total_listens = int(response_data["recenttracks"]["@attr"]["total"])
        except Exception:
            current_app.logger.error(f"Unable to fetch {service_name} user data:", exc_info=True)

    return jsonify({"totalLfmListens": total_listens})


@settings_bp.post('/music-services/<service_name>/disconnect/')
@api_login_required
def music_services_disconnect(service_name: str):
    if service_name.lower() == 'funkwhale':
        # remove all Funkwhale tokens for user
        try:
            service = FunkwhaleService()
            service.remove_user(current_user.id)
            return jsonify({
                'status': 'ok',
                'message': 'Successfully disconnected from Funkwhale'
            })
        except Exception as e:
            current_app.logger.error("Error in disconnect_funkwhale: %s", str(e), exc_info=True)
            raise APIInternalServerError("An error occurred while disconnecting from Funkwhale")
    
    if service_name.lower() == 'navidrome':
        # remove all Navidrome tokens for user
        try:
            service = NavidromeService()
            service.remove_user(current_user.id)
            return jsonify({
                'status': 'ok',
                'message': 'Successfully disconnected from Navidrome'
            })
        except Exception as e:
            current_app.logger.error("Error in disconnect_navidrome: %s", str(e), exc_info=True)
            raise APIInternalServerError("An error occurred while disconnecting from Navidrome")

    try:
        action = json.loads(request.data).get('action', None)
    except json.JSONDecodeError:
        raise BadRequest('Invalid JSON')

    if action and action != 'disable':
        _require_current_user_verified_email()

    # Handle other services
    service = _get_service_or_raise_404(service_name)
    user = service.get_user(current_user.id)
    # this is to support the workflow of changing permissions in a single step
    # we delete the current permissions and then try to authenticate with new ones
    # we should try to delete the current permissions only if the user has connected previously
    if user:
        service.remove_user(current_user.id)

    if not action or action == 'disable':
        return jsonify({"success": True})
    else:
        if service_name == 'spotify':
            permissions = None
            if action == 'both':
                permissions = SPOTIFY_LISTEN_PERMISSIONS | SPOTIFY_IMPORT_PERMISSIONS
            elif action == 'import':
                permissions = SPOTIFY_IMPORT_PERMISSIONS
            elif action == 'listen':
                permissions = SPOTIFY_LISTEN_PERMISSIONS
            if permissions:
                return jsonify({"url": _start_service_authorization(service, permissions)})
        elif service_name == 'soundcloud':
            return jsonify({"url": _start_service_authorization(service, [])})
        elif service_name == 'critiquebrainz':
            if action:
                return jsonify({"url": _start_service_authorization(service, CRITIQUEBRAINZ_SCOPES)})
        elif service_name == 'apple':
            service.add_new_user(user_id=current_user.id)
            return jsonify({"success": True})
        elif service_name == 'qobuz' and action == 'listen':
            if not service.is_oauth_configured():
                raise APIBadRequest("Qobuz OAuth is not configured on this server, connect with your Qobuz login.")
            state = secrets.token_urlsafe(32)
            session[QOBUZ_OAUTH_STATE_SESSION_KEY] = state
            return jsonify({"url": service.get_authorize_url(state)})

    raise BadRequest('Invalid action')


@settings_bp.post('/music-services/<service_name>/set-token/')
@api_login_required
def music_services_set_token(service_name: str):
    if service_name != 'apple':
        raise APIInternalServerError("The set-token method not implemented for this service")

    _require_current_user_verified_email()

    music_user_token = request.data.decode('UTF-8')

    if not music_user_token:
        raise BadRequest('Missing user token in request body')

    apple_service = AppleService()
    apple_service.set_token(user_id=current_user.id, music_user_token=music_user_token)

    return jsonify({"success": True})


@settings_bp.post('/link-listens/')
@api_login_required
def link_listens():
    """ Returns a list of unlinked listens for the user """
    unlinked_listens, created = get_user_missing_musicbrainz_data(db_conn, listens_conn, current_user.id, "cf")
    data = {
        "unlinked_listens": unlinked_listens or [],
        "last_updated": created,
    }
    return jsonify(data)


@settings_bp.get('/', defaults={'path': ''})
@settings_bp.get('/<path:path>/')
@login_required
def index(path):
    return render_template("index.html")
