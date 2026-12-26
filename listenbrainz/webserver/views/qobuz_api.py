from brainzutils.ratelimit import ratelimit
from flask import Blueprint, jsonify, request, current_app

from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, \
    ExternalServiceInvalidGrantError
from listenbrainz.domain.qobuz import QobuzService
from listenbrainz.webserver.decorators import crossdomain
from listenbrainz.webserver.errors import APIBadRequest, APIServiceUnavailable, APIUnauthorized
from listenbrainz.webserver.views.api_tools import validate_auth_header

qobuz_api_bp = Blueprint("qobuz_api_v1", __name__)


def _get_service_and_token(user):
    service = QobuzService()
    if not service.is_configured():
        raise APIServiceUnavailable("Qobuz is not configured on this server.")
    token = service.get_user_auth_token(user["id"])
    if not token:
        raise APIUnauthorized("You need to connect your Qobuz account first.")
    return service, token


def _raise_api_error(error: ExternalServiceError):
    if isinstance(error, ExternalServiceInvalidGrantError):
        raise APIUnauthorized("Your Qobuz session has expired, please reconnect your Qobuz account.")
    if isinstance(error, ExternalServiceAPIError):
        current_app.logger.error("Qobuz API error: %s", str(error))
        raise APIServiceUnavailable("Could not reach Qobuz, please try again later.")
    raise APIBadRequest(str(error))


@qobuz_api_bp.get("/search")
@crossdomain
@ratelimit()
def search_track():
    """ Find the Qobuz track that best matches the given metadata, using the Qobuz account
    connected to the authenticated user.

    :reqheader Authorization: Token <user token>
    :param track: name of the track
    :param artist: name of the artist
    :param isrc: optional ISRC of the recording, preferred over the track and artist names
    :statuscode 200: a JSON object with a ``track`` key, null if no streamable track was found
    :statuscode 400: neither a track nor an artist name or ISRC was provided
    :statuscode 401: the user is not authenticated or has no (valid) Qobuz connection
    :statuscode 503: Qobuz is not configured or could not be reached
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()
    track_name = request.args.get("track")
    artist_name = request.args.get("artist")
    isrc = request.args.get("isrc")
    if not track_name and not artist_name and not isrc:
        raise APIBadRequest("Provide at least one of 'track', 'artist' or 'isrc'.")

    service, token = _get_service_and_token(user)
    try:
        track = service.search_track(token, track_name, artist_name, isrc)
    except ExternalServiceError as e:
        _raise_api_error(e)
    return jsonify({"track": track})


@qobuz_api_bp.get("/track/<int:track_id>/stream")
@crossdomain
@ratelimit()
def get_stream_url(track_id: int):
    """ Get a short-lived URL to stream a Qobuz track, using the Qobuz account connected
    to the authenticated user.

    :reqheader Authorization: Token <user token>
    :statuscode 200: a JSON object with the ``url`` to stream, its ``mime_type`` and ``duration`` in seconds
    :statuscode 400: Qobuz does not allow the user to stream the full track
    :statuscode 401: the user is not authenticated or has no (valid) Qobuz connection
    :statuscode 503: Qobuz is not configured or could not be reached
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()
    service, token = _get_service_and_token(user)
    try:
        stream = service.get_stream_url(token, track_id)
    except ExternalServiceError as e:
        _raise_api_error(e)
    return jsonify(stream)
