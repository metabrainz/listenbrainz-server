import datetime
from uuid import UUID

import psycopg2
import spotipy
from flask import Blueprint, current_app, jsonify, request, make_response
from xml.etree import ElementTree as ET
import requests
from psycopg2.extras import DictCursor

import listenbrainz.db.playlist as db_playlist
import listenbrainz.db.user as db_user
from listenbrainz.db.exceptions import InvalidUser
from listenbrainz.domain.spotify import SpotifyService, SPOTIFY_PLAYLIST_PERMISSIONS
from listenbrainz.domain.apple import AppleService
from listenbrainz.domain.soundcloud import SoundCloudService
from listenbrainz.troi.export import PlaylistExportError, export_to_spotify, export_to_apple_music, export_to_soundcloud
from listenbrainz.troi.import_ms import import_from_spotify, import_from_apple_music, import_from_soundcloud
from listenbrainz.webserver import db_conn, listens_conn
from listenbrainz.metadata_cache.apple.client import Apple
from listenbrainz.metadata_cache.soundcloud.client import SoundCloud
from listenbrainz.webserver.utils import parse_boolean_arg
from listenbrainz.webserver.decorators import crossdomain, api_listens_db_needed, api_musicbrainz_needed
from listenbrainz.webserver.errors import APIBadRequest, APIInternalServerError, APINotFound, APIForbidden, APIError, PlaylistAPIXMLError, APIUnauthorized, APIServiceUnavailable
from brainzutils.ratelimit import ratelimit
from listenbrainz.webserver.views.api_tools import log_raise_400, is_valid_uuid, validate_auth_header, \
    _filter_description_html, get_non_negative_param
from listenbrainz.db.model.playlist import Playlist, WritablePlaylist, WritablePlaylistRecording, \
    PLAYLIST_EXTENSION_URI, PLAYLIST_TRACK_URI_PREFIX, PLAYLIST_URI_PREFIX, PLAYLIST_TRACK_EXTENSION_URI, \
    PLAYLIST_ARTIST_URI_PREFIX, PLAYLIST_RELEASE_URI_PREFIX
from listenbrainz.webserver.views.api import serialize_playlists

playlist_api_bp = Blueprint('playlist_api_v1', __name__)

MAX_RECORDINGS_PER_ADD = 100
MAX_RECORDINGS_PER_REPLACE = 1000
DEFAULT_NUMBER_OF_PLAYLISTS_PER_CALL = 25


def _validate_tags_payload(data):
    """Check the request shape; the tag rules themselves live in db_playlist.add_tags_to_playlist."""
    if not isinstance(data, dict):
        log_raise_400("Invalid JSON document submitted.")
    tags = data.get("tags")
    if tags is None:
        log_raise_400("Missing 'tags' in request body.")
    if type(tags) not in (list, tuple):
        log_raise_400("'tags' must be a list.")
    if any(type(tag) != str for tag in tags):
        log_raise_400("Tag values must be strings.")
    return tags

supported_services = {
    "spotify": SpotifyService,
    "apple_music": AppleService,
    "soundcloud": SoundCloudService
}

def validate_create_playlist_required_items(jspf):
    """Given a JSPF dict, ensure that the title and public fields are present.
    These fields are required only when creating a new playlist"""

    if "playlist" not in jspf:
        log_raise_400("JSPF playlist requires 'playlist' element")

    if "title" not in jspf["playlist"]:
        log_raise_400("JSPF playlist must contain a title element with the title of the playlist.")

    if "public" not in jspf["playlist"].get("extension", {}).get(PLAYLIST_EXTENSION_URI, {}):
        log_raise_400("JSPF playlist.extension.https://musicbrainz.org/doc/jspf#playlist.public field must be given.")


def get_track_recording_mbid(track):
    recording_uris = track.get("identifier", [])
    # This allows identifier to be a list, tuple or string. The string support is a leftover and should
    # be removed after 2025-06, which marks a year or backward compatibility.
    if isinstance(recording_uris, str):
        recording_uris = [recording_uris]

    for recording_uri in recording_uris:
        if recording_uri.startswith(PLAYLIST_TRACK_URI_PREFIX):
            recording_mbid = recording_uri[len(PLAYLIST_TRACK_URI_PREFIX):]
            if is_valid_uuid(recording_mbid):
                return recording_mbid

    return None


def validate_playlist(jspf):
    """
        Given a JSPF dict, ensure that title is present and that if tracks are present
        they have valid URIs or MBIDs specified. If any errors are found 400 is raised.
    """

    if "playlist" not in jspf:
        log_raise_400("JSPF playlist requires 'playlist' element")

    if "title" in jspf["playlist"]:
        title = jspf["playlist"]["title"]
        if not title:
            log_raise_400("JSPF playlist must contain a title element with the title of the playlist.")

    if "public" in jspf["playlist"].get("extension", {}).get(PLAYLIST_EXTENSION_URI, {}):
        public = jspf["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["public"]
        if not isinstance(public, bool):
            log_raise_400("JSPF playlist public field must contain a boolean.")

    try:
        # Collaborators are not required, so only validate if they are set
        for collaborator in jspf["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["collaborators"]:
            if not collaborator:
                log_raise_400("The collaborators field contains an empty value.")
    except KeyError:
        pass

    if "track" not in jspf["playlist"]:
        return

    recording_uri_error = (
        "JSPF playlist track %d must contain a identifier field having a fully qualified URI to a recording_mbid. "
        "(e.g. https://musicbrainz.org/recording/8f3471b5-7e6a-48da-86a9-c1c07a0f47ae)"
    )

    for i, track in enumerate(jspf["playlist"].get("track", [])):
        recording_mbid = get_track_recording_mbid(track)
        if not recording_mbid:
            log_raise_400(recording_uri_error % i)


def serialize_xspf(playlist: Playlist):
    """
        Given a playlist, return a stringified element tree.
        Currently disabled on the front-end because the additional_metadata field in improperly constructed:
        see https://github.com/metabrainz/listenbrainz-server/pull/2298#issuecomment-1485747813
    """

    playlist_root = ET.Element("playlist")
    playlist_root.attrib = {"version": "1", "xmlns": "http://xspf.org/ns/0/"}

    creator = ET.SubElement(playlist_root, "creator")
    creator.text = playlist.creator

    title = ET.SubElement(playlist_root, "title")
    title.text = playlist.name

    identifier = ET.SubElement(playlist_root, "identifier")
    identifier.text = PLAYLIST_URI_PREFIX + str(playlist.mbid)

    date = ET.SubElement(playlist_root, "date")
    date.text = playlist.created.astimezone(datetime.timezone.utc).isoformat()

    if playlist.description:
        annotation = ET.SubElement(playlist_root, "annotation")
        annotation.text = playlist.description

    # Extension
    playlist_extension = ET.SubElement(playlist_root, "extension", application=PLAYLIST_EXTENSION_URI)

    playlist_extension_public = ET.SubElement(playlist_extension, "public")
    playlist_extension_public.text = str(playlist.public).lower()

    playlist_extension_creator = ET.SubElement(playlist_extension, "creator")
    playlist_extension_creator.text = playlist.creator

    if playlist.last_updated:
        playlist_extension_last_modified_at = ET.SubElement(playlist_extension, "last_modified_at")
        playlist_extension_last_modified_at.text = playlist.last_updated.astimezone(datetime.timezone.utc).isoformat()

    if playlist.copied_from_id is not None:
        if playlist.copied_from_mbid is None:
            playlist_extension_copied_from_deleted = ET.SubElement(playlist_extension, "playlist_extension_copied_from_deleted")
            playlist_extension_copied_from_deleted.text = "true"
        else:
            playlist_extension_copied_from_mbid = ET.SubElement(playlist_extension, "copied_from_mbid")
            playlist_extension_copied_from_mbid.text = PLAYLIST_URI_PREFIX + str(playlist.copied_from_mbid)

    if playlist.created_for_id:
        playlist_extension_created_for = ET.SubElement(playlist_extension, "created_for")
        playlist_extension_created_for.text = playlist.created_for

    if playlist.collaborators:
        playlist_extension_collaborators = ET.SubElement(playlist_extension, "collaborators")
        for collaborator in playlist.collaborators:
            playlist_extension_collaborator = ET.SubElement(playlist_extension_collaborators, "collaborator")
            playlist_extension_collaborator.text = collaborator

    if playlist.additional_metadata:
        playlist_extension_additional_metadata = ET.SubElement(playlist_extension, "additional_metadata")
        for key, value in playlist.additional_metadata.items():
            if isinstance(value, dict):
                # Handle dictionary-type metadata
                dict_metadata_item = ET.SubElement(playlist_extension_additional_metadata, key)
                for nested_key, nested_value in value.items():
                    nested_item = ET.SubElement(dict_metadata_item, nested_key)
                    nested_item.text = str(nested_value)
            else:
                # Handle simple scalar values
                simple_item = ET.SubElement(playlist_extension_additional_metadata, key)
                simple_item.text = str(value)

    track_list = ET.SubElement(playlist_root, "trackList")
    for rec in playlist.recordings:
        tr = ET.SubElement(track_list, "track")

        tr_identifier = ET.SubElement(tr, "identifier")
        tr_identifier.text = PLAYLIST_TRACK_URI_PREFIX + str(rec.mbid)

        if rec.artist_credit:
            tr_creator = ET.SubElement(tr, "creator")
            tr_creator.text = rec.artist_credit

        if rec.release_name:
            tr_album = ET.SubElement(tr, "album")
            tr_album.text = rec.release_name

        if rec.title:
            tr_title = ET.SubElement(tr, "title")
            tr_title.text = rec.title

        tr_extension = ET.SubElement(tr, "extension", application=PLAYLIST_TRACK_EXTENSION_URI)

        tr_extension_added_by = ET.SubElement(tr_extension, "added_by")
        tr_extension_added_by.text = rec.added_by

        tr_extension_added_at = ET.SubElement(tr_extension, "added_at")
        tr_extension_added_at.text = rec.created.astimezone(datetime.timezone.utc).isoformat()

        if rec.artist_mbids:
            tr_extension_artist_identifiers = ET.SubElement(tr_extension, "artist_identifiers")
            for artist_mbid in rec.artist_mbids:
                artist_identifier = ET.SubElement(tr_extension_artist_identifiers, "identifier")
                artist_identifier.text = PLAYLIST_ARTIST_URI_PREFIX + str(artist_mbid)

        if rec.release_mbid:
            tr_extension_release_identifier = ET.SubElement(tr_extension, "release_identifier")
            tr_extension_release_identifier.text = PLAYLIST_RELEASE_URI_PREFIX + str(rec.release_mbid)

    ET.indent(playlist_root, space="\t", level=0)

    return ET.tostring(playlist_root, encoding="unicode", method="xml")


def validate_move_data(data):
    """
        Check that the passed JSON for a move recordings endpoint call are valid. Raise 400 with
        error message if not.
    """

    if "mbid" not in data or "from" not in data or "to" not in data or "count" not in data:
        log_raise_400("post data for a move instruction must include the keys 'from', 'to', 'count' and 'mbid'.")

    if not is_valid_uuid(data["mbid"]):
        log_raise_400("move instruction mbid is not a valid mbid.")

    try:
        from_value = int(data["from"])
        to_value = int(data["to"])
        count_value = int(data["count"])
        if from_value < 0 or to_value < 0 or count_value <= 0:
            raise ValueError
    except ValueError:
        log_raise_400("move instruction values for 'from', 'to' and 'count' must all be positive integers.")


def validate_delete_data(data):
    """
        Check that the passed JSON for a delete recordings endpoint call are valid. Raise 400 with
        error message if not.
    """

    if "index" not in data or "count" not in data:
        log_raise_400("post data for a remove instruction must include the keys 'index' and 'count'.")

    try:
        index_value = int(data["index"])
        count_value = int(data["count"])
        if index_value < 0 or count_value <= 0:
            raise ValueError
    except ValueError:
        log_raise_400("delete instruction values for 'index' and 'count' must all be positive integers.")


def fetch_playlist_recording_metadata(playlist: Playlist):
    """
        This interim function will soon be replaced with a more complete service layer
    """
    # Local dev often does not have a MusicBrainz database.
    if not current_app.config.get("MB_DATABASE_URI"):
        return None

    mbids = [str(item.mbid) for item in playlist.recordings]
    if not mbids:
        return

    try:
        with psycopg2.connect(current_app.config["MB_DATABASE_URI"]) as mb_conn, \
                mb_conn.cursor(cursor_factory=DictCursor) as mb_curs, \
                listens_conn.connection.cursor(cursor_factory=DictCursor) as listens_curs:
            db_playlist.get_playlist_recordings_metadata(mb_curs, listens_curs, playlist)
    except Exception:
        current_app.logger.error("Error while fetching metadata for a playlist: ", exc_info=True)
        raise APIInternalServerError("Failed to fetch metadata for a playlist. Please try again.")


@playlist_api_bp.post("/create")
@crossdomain
@ratelimit()
def create_playlist():
    """
    Create a playlist. The playlist must be in JSPF format with MusicBrainz extensions, which is defined
    here: https://musicbrainz.org/doc/jspf . To create an empty playlist, you can send an empty playlist
    with only the title field filled out. If you would like to create a playlist populated with recordings,
    each of the track items in the playlist must have an identifier element that contains the MusicBrainz
    recording that includes the recording MBID.

    When creating a playlist, only the playlist title and the track identifier elements will be used -- all
    other elements in the posted JSPF wil be ignored.

    If a created_for field is found and the user is not an approved playlist bot, then a 403 forbidden will be raised.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist accepted.
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. The submitting user is not allowed to create playlists for other users.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    data = request.json
    validate_create_playlist_required_items(data)
    validate_playlist(data)

    public = data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["public"]
    collaborators = data.get("playlist", {}). \
        get("extension", {}).get(PLAYLIST_EXTENSION_URI, {}). \
        get("collaborators", [])

    if type(collaborators) not in (list, tuple):
        log_raise_400("Collaborators must be a list.")

    for collaborator in collaborators:
        if type(collaborator) != str:
            log_raise_400("Collaborator names must be strings.")

    # Uniquify collaborators list
    collaborators = list(set(collaborators))

    # Don't allow creator to also be a collaborator
    if user["musicbrainz_id"] in collaborators:
        collaborators.remove(user["musicbrainz_id"])

    username_lookup = list(collaborators)
    created_for = data["playlist"]["extension"][PLAYLIST_EXTENSION_URI].get("created_for", None)
    if created_for:
        username_lookup.append(created_for)
    # The else: clause below can be removed as of 2025-06.
    else:
        created_for = data["playlist"].get("created_for", None)
        if created_for:
            username_lookup.append(created_for)

    users = {}
    if username_lookup:
        users = db_user.get_many_users_by_mb_id(db_conn, username_lookup)

    collaborator_ids = []
    for collaborator in collaborators:
        if collaborator.lower() not in users:
            log_raise_400("Collaborator {} doesn't exist".format(collaborator))
        collaborator_ids.append(users[collaborator.lower()]["id"])

    # filter description
    description = data["playlist"].get("annotation", None)
    if description is not None and user["musicbrainz_id"] not in current_app.config["APPROVED_PLAYLIST_BOTS"]:
        description = _filter_description_html(description)

    # Check to see if the submitted playlist has additional_metadata defined and the current user an approved
    # playlist submitter; if so, load the metadata from the JSPF playlist and add to the new playlist
    additional_metadata = None
    if user["musicbrainz_id"] in current_app.config["APPROVED_PLAYLIST_BOTS"]:
        try:
            additional_metadata = data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["additional_metadata"]
        except KeyError:
            pass

    playlist = WritablePlaylist(name=data['playlist']['title'],
                                creator_id=user["id"],
                                description=description,
                                collaborator_ids=collaborator_ids,
                                collaborators=collaborators,
                                public=public,
                                additional_metadata=additional_metadata)

    if data["playlist"]["extension"][PLAYLIST_EXTENSION_URI].get("created_for", None):
        if user["musicbrainz_id"] not in current_app.config["APPROVED_PLAYLIST_BOTS"]:
            raise APIForbidden("Playlist contains a created_for field, but submitting user is not an approved playlist bot.")
        created_for_user = users.get(data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["created_for"].lower())
        if not created_for_user:
            log_raise_400("created_for user does not exist.")
        playlist.created_for_id = created_for_user["id"]

    if "track" in data["playlist"]:
        for track in data["playlist"]["track"]:
            try:
                # This if statement can be replaced with the first option (is list) as of 2025-06.
                if isinstance(track['identifier'], list) or isinstance(track['identifier'], tuple):
                    playlist.recordings.append(
                        WritablePlaylistRecording(mbid=UUID(track['identifier'][0][len(PLAYLIST_TRACK_URI_PREFIX):]),
                                                  added_by_id=user["id"]))
                else:
                    playlist.recordings.append(
                        WritablePlaylistRecording(mbid=UUID(track['identifier'][len(PLAYLIST_TRACK_URI_PREFIX):]),
                                                  added_by_id=user["id"]))
            except ValueError:
                log_raise_400("Invalid recording MBID found in submitted recordings")

    try:
        playlist = db_playlist.create(db_conn, playlist)
    except InvalidUser as e:
        log_raise_400(str(e))
    except Exception as e:
        current_app.logger.error("Error while creating new playlist: {}".format(e))
        raise APIInternalServerError("Failed to create the playlist. Please try again.")

    return jsonify({'status': 'ok', 'playlist_mbid': playlist.mbid})


@playlist_api_bp.get("/search")
@crossdomain
@ratelimit()
def search_playlist():
    """
    Search for public playlists by name or description.

    The search is a fuzzy match based on PostgreSQL trigram similarity and is performed against
    the playlist title and description. Results are ordered by decreasing similarity.
    The query is treated as a plain string.
    The search query must be at least 3 characters long.

    :param query: The search query string.
    :type query: ``str``
    :statuscode 200: Yay, you have data!
    :statuscode 400: invalid query string, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :resheader Content-Type: *application/json*
    """

    query = request.args.get("query")
    count = get_non_negative_param("count", DEFAULT_NUMBER_OF_PLAYLISTS_PER_CALL)
    offset = get_non_negative_param("offset", 0)

    if not query or len(query) < 3:
        log_raise_400("Query string must be at least 3 characters long.")

    playlists, playlist_count = db_playlist.search_playlist(db_conn, query, count, offset)

    return jsonify(serialize_playlists(playlists, playlist_count, count, offset))


@playlist_api_bp.post("/edit/<playlist_mbid>")
@crossdomain
@ratelimit()
def edit_playlist(playlist_mbid):
    """
    Edit the private/public status, name, description or list of collaborators for an exising playlist.
    The Authorization header must be set and correspond to the owner of the playlist otherwise a 403
    error will be returned. All fields will be overwritten with new values.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist accepted.
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. The subitting user is not allowed to edit playlists for other users.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    data = request.json
    validate_playlist(data)

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, False)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if playlist.creator_id != user["id"]:
        raise APIForbidden("You are not allowed to edit this playlist.")

    try:
        playlist.public = data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["public"]
    except KeyError:
        pass

    if "annotation" in data["playlist"]:
        # If the annotation key exists but the value is empty ("" or None),
        # unset the description
        description = data["playlist"]["annotation"]
        if description:
            description = _filter_description_html(description)
        else:
            description = None
        playlist.description = description

    if data["playlist"].get("title"):
        playlist.name = data["playlist"]["title"]

    collaborators = data.get("playlist", {}). \
        get("extension", {}).get(PLAYLIST_EXTENSION_URI, {}). \
        get("collaborators", [])
    users = {}

    # Uniquify collaborators list
    collaborators = list(set(collaborators))

    # Don't allow creator to also be a collaborator
    if user["musicbrainz_id"] in collaborators:
        collaborators.remove(user["musicbrainz_id"])

    if collaborators:
        users = db_user.get_many_users_by_mb_id(db_conn, collaborators)

    collaborator_ids = []
    for collaborator in collaborators:
        if collaborator.lower() not in users:
            log_raise_400("Collaborator {} doesn't exist".format(collaborator))
        collaborator_ids.append(users[collaborator.lower()]["id"])

    try:
        if "additional_metadata" in data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]:
            playlist.additional_metadata = data["playlist"]["extension"][PLAYLIST_EXTENSION_URI]["additional_metadata"]
    except KeyError:
        pass

    playlist.collaborators = collaborators
    playlist.collaborator_ids = collaborator_ids

    db_playlist.update_playlist(db_conn, playlist)

    return jsonify({'status': 'ok'})


@playlist_api_bp.get("/<playlist_mbid>")
@crossdomain
@ratelimit()
@api_listens_db_needed
def get_playlist(playlist_mbid):
    """
    Fetch the given playlist.

    :param playlist_mbid: The playlist mbid to fetch.
    :type playlist_mbid: ``str``
    :param fetch_metadata: Optional, pass value 'false' to skip lookup up recording metadata
    :type fetch_metadata: ``bool``
    :statuscode 200: Yay, you have data!
    :statuscode 404: Playlist not found
    :statuscode 401: Invalid authorization. See error message for details.
    :resheader Content-Type: *application/json*
    """

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    fetch_metadata = parse_boolean_arg("fetch_metadata", True)

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, True)
    if playlist is None:
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    user = validate_auth_header(optional=True)
    user_id = None
    if user:
        user_id = user["id"]
    if not playlist.is_visible_by(user_id):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if fetch_metadata:
        fetch_playlist_recording_metadata(playlist)

    return jsonify(playlist.serialize_jspf())


@playlist_api_bp.get("/<playlist_mbid>/xspf")
@crossdomain
@ratelimit()
@api_listens_db_needed
def get_playlist_xspf(playlist_mbid):
    """
    Fetch the given playlist as XSPF.

    :param playlist_mbid: The playlist mbid to fetch.
    :type playlist_mbid: ``str``
    :param fetch_metadata: Optional, pass value 'false' to skip lookup up recording metadata
    :type fetch_metadata: ``bool``
    :statuscode 200: Yay, you have data!
    :statuscode 404: Playlist not found
    :statuscode 401: Invalid authorization. See error message for details.
    :resheader Content-Type: *application/xspf+xml*
    """

    if not is_valid_uuid(playlist_mbid):
        raise PlaylistAPIXMLError("Provided playlist ID is invalid.", status_code=400)

    fetch_metadata = parse_boolean_arg("fetch_metadata", True)

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, True)

    if playlist is None:
        raise PlaylistAPIXMLError("Cannot find playlist: %s" % playlist_mbid, status_code=404)

    try:
        user = validate_auth_header(optional=True)
    except APIUnauthorized as e:
        raise PlaylistAPIXMLError(str(e), status_code=401)

    user_id = user['id'] if user else None

    if not playlist.is_visible_by(user_id):
        raise PlaylistAPIXMLError("Invalid authorization to access playlist.", status_code=401)

    try:
        if fetch_metadata:
            fetch_playlist_recording_metadata(playlist)

        xspf_data = serialize_xspf(playlist)
        serialized_xspf_response = make_response(xspf_data)
        serialized_xspf_response.content_type = 'text/xml'
        return serialized_xspf_response

    except Exception as e:
        # Catch any other exceptions like database connectivity issues etc.
        current_app.logger.error("Failed to export playlist XSPF:", exc_info=True)
        raise PlaylistAPIXMLError("Internal server error occurred.", status_code=500)


@playlist_api_bp.post("/<playlist_mbid>/item/add/<int:offset>")
@playlist_api_bp.post("/<playlist_mbid>/item/add", defaults={'offset': None})
@crossdomain
@ratelimit()
def add_playlist_item(playlist_mbid, offset):
    """
    Append recordings to an existing playlist by posting a playlist with one of more recordings in it.
    The playlist must be in JSPF format with MusicBrainz extensions, which is defined here:
    https://musicbrainz.org/doc/jspf .

    If the offset is provided in the URL, then the recordings will be added at that offset,
    otherwise they will be added at the end of the playlist.

    You may only add :data:`~webserver.views.playlist_api.MAX_RECORDINGS_PER_ADD` recordings in one
    call to this endpoint.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist accepted.
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. the requesting user was not allowed to carry out this operation.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()
    if offset is not None and offset < 0:
        log_raise_400("Offset must be a positive integer.")

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if not playlist.is_modifiable_by(user["id"]):
        raise APIForbidden("You are not allowed to add recordings to this playlist.")

    data = request.json
    validate_playlist(data)

    if len(data["playlist"]["track"]) > MAX_RECORDINGS_PER_ADD:
        log_raise_400("You may only add max %d recordings per call." % MAX_RECORDINGS_PER_ADD)

    precordings = []
    if "track" in data["playlist"]:
        for track in data["playlist"]["track"]:
            recording_mbid = get_track_recording_mbid(track)
            if not recording_mbid:
                log_raise_400("Track %d has an invalid identifier field, it must be a complete URI.")
            precordings.append(WritablePlaylistRecording(mbid=UUID(recording_mbid), added_by_id=user["id"]))

    try:
        db_playlist.add_recordings_to_playlist(db_conn, playlist, precordings, offset)
    except Exception as e:
        current_app.logger.error("Error while adding recordings to playlist: {}".format(e))
        raise APIInternalServerError("Failed to add recordings to the playlist. Please try again.")

    return jsonify({'status': 'ok'})


@playlist_api_bp.post("/<playlist_mbid>/item/move")
@crossdomain
@ratelimit()
def move_playlist_item(playlist_mbid):
    """

    To move an item in a playlist, the POST data needs to specify the recording MBID and current index
    of the track to move (from), where to move it to (to) and how many tracks from that position should
    be moved (count). The format of the post data should look as follows:

    .. code-block:: json

        {
            "mbid": "<mbid>",
            "from": 3,
            "to": 4,
            "count": 2
        }

    :reqheader Authorization: Token <user token>
    :statuscode 200: move operation succeeded
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. the requesting user was not allowed to carry out this operation.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if not playlist.is_modifiable_by(user["id"]):
        raise APIForbidden("You are not allowed to move recordings in this playlist.")

    data = request.json
    validate_move_data(data)

    try:
        db_playlist.move_recordings(db_conn, playlist, data['from'], data['to'], data['count'])
    except ValueError as e:
        log_raise_400(str(e))
    except Exception as e:
        current_app.logger.error("Error while moving recordings in the playlist: {}".format(e))
        raise APIInternalServerError("Failed to move recordings in the playlist. Please try again.")

    return jsonify({'status': 'ok'})


@playlist_api_bp.post("/<playlist_mbid>/item/delete")
@crossdomain
@ratelimit()
def delete_playlist_item(playlist_mbid):
    """

    To delete an item in a playlist, the POST data needs to specify the recording MBID and current index
    of the track to delete, and how many tracks from that position should be moved deleted. The format of the
    post data should look as follows:

    .. code-block:: json

        {
            "index": 3,
            "count": 2
        }

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist accepted.
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. the requesting user was not allowed to carry out this operation.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if not playlist.is_modifiable_by(user["id"]):
        raise APIForbidden("You are not allowed to remove recordings from this playlist.")

    data = request.json
    validate_delete_data(data)

    try:
        db_playlist.delete_recordings_from_playlist(db_conn, playlist, data['index'], data['count'])
    except ValueError as e:
        log_raise_400(str(e))
    except Exception as e:
        current_app.logger.error("Error while deleting recordings from playlist: {}".format(e))
        raise APIInternalServerError("Failed to delete recordings from the playlist. Please try again.")

    return jsonify({'status': 'ok'})


@playlist_api_bp.post("/<playlist_mbid>/item/replace")
@crossdomain
@ratelimit()
def replace_playlist_items(playlist_mbid):
    """
    Replace all the recordings in an existing playlist with the recordings in the posted playlist, in
    their given order. This avoids having to delete every item and add them back in batches. The playlist
    must be in JSPF format with MusicBrainz extensions, which is defined here: https://musicbrainz.org/doc/jspf .
    Only the track identifiers are used; the playlist's title, description and other fields are not changed.

    Posting an empty ``track`` list removes all the recordings from the playlist. You may send at most
    :data:`~webserver.views.playlist_api.MAX_RECORDINGS_PER_REPLACE` recordings in one call to this endpoint.

    .. code-block:: json

        {
            "playlist": {
                "track": [
                    {"identifier": ["https://musicbrainz.org/recording/e8f9b188-f819-4e43-ab0f-4bd26ce9ff56"]}
                ]
            }
        }

    :reqheader Authorization: Token <user token>
    :statuscode 200: the recordings were replaced.
    :statuscode 400: invalid JSON sent, see error message for details.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. the requesting user was not allowed to carry out this operation.
    :statuscode 404: the playlist doesn't exist or isn't visible to the requesting user.
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, False)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if not playlist.is_modifiable_by(user["id"]):
        raise APIForbidden("You are not allowed to replace the recordings in this playlist.")

    data = request.json
    validate_playlist(data)

    if "track" not in data["playlist"]:
        log_raise_400("JSPF playlist must contain a track list. Send an empty list to remove all recordings.")

    tracks = data["playlist"]["track"]
    if len(tracks) > MAX_RECORDINGS_PER_REPLACE:
        log_raise_400("You may only send max %d recordings per call." % MAX_RECORDINGS_PER_REPLACE)

    # validate_playlist has already checked that every track has a valid recording MBID
    precordings = [
        WritablePlaylistRecording(mbid=UUID(get_track_recording_mbid(track)), added_by_id=user["id"])
        for track in tracks
    ]

    try:
        db_playlist.replace_recordings_in_playlist(db_conn, playlist, precordings)
    except Exception as e:
        current_app.logger.error("Error while replacing recordings in playlist: {}".format(e))
        raise APIInternalServerError("Failed to replace the recordings in the playlist. Please try again.")

    return jsonify({'status': 'ok'})


@playlist_api_bp.post("/<playlist_mbid>/delete")
@crossdomain
@ratelimit()
def delete_playlist(playlist_mbid):
    """

    Delete a playlist. POST body data does not need to contain anything.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist deleted.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 403: forbidden. the requesting user was not allowed to carry out this operation.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if playlist.creator_id != user["id"]:
        raise APIForbidden("You are not allowed to delete this playlist.")

    try:
        db_playlist.delete_playlist(db_conn, playlist)
    except Exception as e:
        current_app.logger.error("Error deleting playlist: {}".format(e))
        raise APIInternalServerError("Failed to delete the playlist. Please try again.")

    return jsonify({'status': 'ok'})


@playlist_api_bp.post("/<playlist_mbid>/copy")
@crossdomain
@ratelimit()
def copy_playlist(playlist_mbid):
    """

    Copy a playlist -- the new playlist will be given the name "Copy of <playlist_name>".
    POST body data does not need to contain anything.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlist copied.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """

    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    try:
        new_playlist = db_playlist.copy_playlist(db_conn, playlist, user["id"])
    except InvalidUser as e:
        log_raise_400(str(e))
    except Exception as e:
        current_app.logger.error("Error copying playlist: {}".format(e))
        raise APIInternalServerError("Failed to copy the playlist. Please try again.")

    return jsonify({'status': 'ok', 'playlist_mbid': new_playlist.mbid})


@playlist_api_bp.post("/<playlist_mbid>/tags")
@crossdomain
@ratelimit()
def add_playlist_tags(playlist_mbid):
    """Add one or more tags to a playlist.

    Only the playlist owner can edit tags. Collaborators can view tags but cannot modify them.
    """
    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, False)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if playlist.creator_id != user["id"]:
        raise APIForbidden("You are not allowed to edit tags on this playlist.")

    tags = _validate_tags_payload(request.json)
    try:
        added = db_playlist.add_tags_to_playlist(db_conn, playlist.id, tags)
    except ValueError as e:
        log_raise_400(str(e))
    except Exception:
        current_app.logger.error("Error while adding tags to playlist: ", exc_info=True)
        raise APIInternalServerError("Failed to add tags to the playlist. Please try again.")

    return jsonify({"status": "ok", "added": added})


@playlist_api_bp.delete("/<playlist_mbid>/tags/<path:tag>")
@crossdomain
@ratelimit()
def delete_playlist_tag(playlist_mbid, tag):
    """Remove a tag from a playlist. Only the playlist owner can edit tags."""
    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid, False)
    if playlist is None or not playlist.is_visible_by(user["id"]):
        raise APINotFound("Cannot find playlist: %s" % playlist_mbid)

    if playlist.creator_id != user["id"]:
        raise APIForbidden("You are not allowed to edit tags on this playlist.")

    try:
        db_playlist.remove_tag_from_playlist(db_conn, playlist.id, tag)
    except Exception:
        current_app.logger.error("Error while removing tag from playlist: ", exc_info=True)
        raise APIInternalServerError("Failed to remove the tag from the playlist. Please try again.")

    return jsonify({"status": "ok"})


@playlist_api_bp.route("/<playlist_mbid>/export/<service>", methods=["POST", "OPTIONS"])
@crossdomain
@ratelimit()
def export_playlist(playlist_mbid, service):
    """

    Export a playlist to an external service, given a playlist MBID.

    :reqheader Authorization: Token <user token>
    :param playlist_mbid: The playlist mbid to export.
    :param is_public: Should the exported playlist be public or not?
    :statuscode 200: playlist copied.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    if not is_valid_uuid(playlist_mbid):
        log_raise_400("Provided playlist ID is invalid.")

    if service not in supported_services:
        raise APIBadRequest(f"Service {service} is not supported. "
                            f"Supported services are: 'spotify', 'apple_music', 'soundcloud'.")

    service_class = supported_services[service]()

    if service == "spotify":
        token = service_class.get_user(user["id"], refresh=True)
    elif service == "apple_music":
        token = service_class.get_user(user["id"])
    elif service == "soundcloud":
        token = service_class.get_user(user["id"])

    if not token:
        raise APIBadRequest(f"Service {service} is not linked. Please link your {service} account first.")

    if service == "spotify":
        export_permissions = ["playlist-modify-public", "playlist-modify-private"]
        token_scopes = set(token["scopes"])
        missing = [s for s in export_permissions if s not in token_scopes]
        if missing:
            missing_scopes = ", ".join(missing)
            raise APIBadRequest(
                f"Missing scopes {missing_scopes} to export playlists."
                " Please relink your spotify account from ListenBrainz settings with appropriate scopes"
                " to use this feature."
            )

    is_public = parse_boolean_arg("is_public", True)
    try:
        if service == "spotify":
            url = export_to_spotify(user["auth_token"], token["access_token"], is_public, playlist_mbid=playlist_mbid)
        elif service == "apple_music":
            url = export_to_apple_music(user["auth_token"], token["access_token"], token["refresh_token"], is_public, playlist_mbid=playlist_mbid)
        elif service == "soundcloud":
            url = export_to_soundcloud(user["auth_token"], token["access_token"], is_public, playlist_mbid=playlist_mbid)
        return jsonify({"external_url": url})
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)
    except PlaylistExportError as exc:
        raise APIError(str(exc), 502)
    except Exception as exc:
        current_app.logger.exception("Failed to export playlist to %s", service)
        raise APIError(f"Failed to export playlist to {service}: {str(exc)}", 500)


@playlist_api_bp.get("/import/<service>")
@crossdomain
@ratelimit()
def import_playlist_from_music_service(service):
    """
    Get playlists from chosen Music Service.

    :reqheader Authorization: Token <user token>
    :statuscode 200: playlists are fetched.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlists not found
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    if service not in supported_services:
        raise APIBadRequest(f"Service {service} is not supported. "
                            f"Supported services are: 'spotify', 'apple_music', 'soundcloud'.")

    service_class = supported_services[service]()
    if service == "spotify":
        token = service_class.get_user(user["id"], refresh=True)
    elif service == "apple_music":
        # TODO: implement refresh token for AppleMusic
        token = service_class.get_user(user["id"])
    elif service == "soundcloud":
        token = service_class.get_user(user["id"])

    if not token:
        raise APIBadRequest(f"Service {service} is not linked. Please link your {service} account first.")

    if service == "apple_music" and not token.get("refresh_token"):
        raise APIBadRequest("Not authorized to Apple Music. Please link your account first.")

    if service == "spotify" and not SPOTIFY_PLAYLIST_PERMISSIONS.issubset(set(token["scopes"])):
        missing_scopes = ", ".join(SPOTIFY_PLAYLIST_PERMISSIONS - set(token["scopes"]))
        raise APIBadRequest(f"Missing scopes {missing_scopes} to manage playlists."
                            f" Please relink your {service} account from ListenBrainz settings with appropriate scopes"
                            f" to use this feature.")

    try:
        if service == "spotify":
            spotify = spotipy.Spotify(auth=token["access_token"])
            results = spotify.current_user_playlists()
            playlists = results["items"]
            while results["next"]:
                results = spotify.next(results)
                playlists.extend(results["items"])
            return jsonify(playlists)
        elif service == "apple_music":
            apple = Apple()
            playlists = apple.get_user_data("https://api.music.apple.com/v1/me/library/playlists/", token["refresh_token"])
            return jsonify(playlists.get("data", []))
        elif service == "soundcloud":
            soundcloud = SoundCloud(token["access_token"])
            playlists = soundcloud.get("https://api.soundcloud.com/me/playlists/")
            return jsonify(playlists)
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)


@playlist_api_bp.get("/import/musicbrainz/collections")
@crossdomain
@ratelimit()
@api_musicbrainz_needed
def import_musicbrainz_collections():
    """List the authenticated user's MusicBrainz recording and release collections."""
    user = validate_auth_header()

    if not current_app.config.get("MB_DATABASE_URI"):
        raise APIServiceUnavailable("MusicBrainz database is not configured on this server.")

    if not user.get("musicbrainz_row_id"):
        raise APIBadRequest(
            "Your ListenBrainz account is not linked to a MusicBrainz account."
        )

    try:
        with psycopg2.connect(current_app.config["MB_DATABASE_URI"]) as mb_conn, \
                mb_conn.cursor(cursor_factory=DictCursor) as mb_curs:
            mb_curs.execute(
                """
                  SELECT ec.gid::text AS mbid
                       , ec.name AS name
                       , ec.public AS public
                       , ect.entity_type AS entity_type
                       , CASE ect.entity_type
                             WHEN 'recording' THEN (
                               SELECT COUNT(*)::int
                                 FROM musicbrainz.editor_collection_recording ecr
                                 JOIN musicbrainz.recording r
                                   ON r.id = ecr.recording
                                WHERE ecr.collection = ec.id
                             )
                             WHEN 'release' THEN (
                               SELECT COUNT(*)::int
                                 FROM musicbrainz.editor_collection_release ecrel
                                 JOIN musicbrainz.release rel
                                   ON rel.id = ecrel.release
                                WHERE ecrel.collection = ec.id
                             )
                             ELSE 0
                         END AS item_count
                    FROM musicbrainz.editor_collection ec
                    JOIN musicbrainz.editor_collection_type ect
                      ON ect.id = ec.type
                   WHERE ec.editor = %s
                     AND ect.entity_type IN ('recording', 'release')
                ORDER BY LOWER(ec.name)
                """,
                (user["musicbrainz_row_id"],),
            )
            collections = mb_curs.fetchall()
    except Exception:
        current_app.logger.error("Error fetching MusicBrainz collections:", exc_info=True)
        raise APIInternalServerError("Failed to fetch MusicBrainz collections. Please try again.")

    return jsonify([
        {
            "mbid": row["mbid"],
            "name": row["name"],
            "public": bool(row["public"]),
            "entity_type": row["entity_type"],
            "item_count": int(row["item_count"] or 0),
        }
        for row in collections
    ])


@playlist_api_bp.get("/spotify/<playlist_id>/tracks")
@crossdomain
@ratelimit()
def import_tracks_from_spotify_playlist(playlist_id):
    """

    Import a playlist's tracks from Spotify and convert them to JSPF.

    :reqheader Authorization: Token <user token>
    :param playlist_id: The Spotify playlist id to get the tracks from
    :statuscode 200: tracks are fetched and converted.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    spotify_service = SpotifyService()
    token = spotify_service.get_user(user["id"], refresh=True)
    if not token:
        raise APIBadRequest(f"Service Spotify is not linked. Please link your Spotify account first.")

    if not SPOTIFY_PLAYLIST_PERMISSIONS.issubset(set(token["scopes"])):
        missing_scopes = ", ".join(SPOTIFY_PLAYLIST_PERMISSIONS - set(token["scopes"]))
        raise APIBadRequest(f"Missing scopes {missing_scopes} to manage playlists."
                            f" Please relink your Spotify account from ListenBrainz settings with appropriate scopes"
                            f" to use this feature.")

    try:
        playlist = import_from_spotify(token["access_token"], user["auth_token"], playlist_id)
        return playlist
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)


@playlist_api_bp.get("/apple_music/<playlist_id>/tracks")
@crossdomain
@ratelimit()
def import_tracks_from_apple_playlist(playlist_id):
    """

    Import a playlist's tracks from Apple Music and convert them to JSPF.

    :reqheader Authorization: Token <user token>
    :param playlist_id: The Apple Music playlist id to get the tracks from
    :statuscode 200: tracks are fetched and converted.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    apple_service = AppleService()
    # TODO: implement refresh token for AppleMusic
    token = apple_service.get_user(user["id"])

    if not token["refresh_token"]:
        raise APIBadRequest("Not authorized to Apple Music. Please link your account first.")

    if not token:
        raise APIBadRequest(f"Service Apple Music is not linked. Please link your Apple Music account first.")

    try:
        playlist = import_from_apple_music(token["access_token"], token["refresh_token"], user["auth_token"], playlist_id)
        return playlist
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)


@playlist_api_bp.get("/soundcloud/<playlist_id>/tracks")
@crossdomain
@ratelimit()
def import_tracks_from_soundcloud_playlist(playlist_id):
    """
    Import a playlist tracks from a SoundCloud and convert them to JSPF.
    
    :reqheader Authorization: Token <user token>
    :param playlist_id: The SoundCloud playlist id to get the tracks from
    :statuscode 200: tracks are fetched and converted.
    :statuscode 401: invalid authorization. See error message for details.
    :statuscode 404: Playlist not found
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    soundcloud_service = SoundCloudService()
    token = soundcloud_service.get_user(user["id"])
    if not token:
        raise APIBadRequest(f"Service SoundCloud is not linked. Please link your SoundCloud account first.")

    try:
        playlist = import_from_soundcloud(token["access_token"], user["auth_token"], playlist_id)
        return playlist
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)


@playlist_api_bp.post("/export-jspf/<service>")
@crossdomain
@ratelimit()
def export_playlist_jspf(service):
    """

    Export a playlist to an external service from JSPF POSTed to this endpoint.

    :reqheader Authorization: Token <user token>
    :param is_public: Should the exported playlist be public or not?
    :statuscode 200: playlist copied.
    :statuscode 401: invalid authorization. See error message for details.
    :resheader Content-Type: *application/json*
    """
    user = validate_auth_header()

    if service not in supported_services:
        raise APIBadRequest(f"Service {service} is not supported. "
                            f"Supported services are: 'spotify', 'apple_music', 'soundcloud'.")

    service_class = supported_services[service]()

    if service == "spotify":
        token = service_class.get_user(user["id"], refresh=True)
    elif service == "apple_music":
        token = service_class.get_user(user["id"])
    elif service == "soundcloud":
        token = service_class.get_user(user["id"])

    if not token:
        raise APIBadRequest(f"Service {service} is not linked. Please link your {service} account first.")

    if service == 'spotify' and not SPOTIFY_PLAYLIST_PERMISSIONS.issubset(set(token["scopes"])):
        missing_scopes = ", ".join(SPOTIFY_PLAYLIST_PERMISSIONS - set(token["scopes"]))
        raise APIBadRequest(f"Missing scopes {missing_scopes} to manage playlists."
                            f" Please relink your {service} account from ListenBrainz settings with appropriate scopes"
                            f" to use this feature.")

    is_public = parse_boolean_arg("is_public", True)
    jspf = {"playlist": request.json}
    try:
        if service == "spotify":
            url = export_to_spotify(user["auth_token"], token["access_token"], is_public, jspf=jspf)
        elif service == "apple_music":
            url = export_to_apple_music(user["auth_token"], token["access_token"], token["refresh_token"], is_public, jspf=jspf)
        elif service == "soundcloud":
            url = export_to_soundcloud(user["auth_token"], token["access_token"], is_public, jspf=jspf)
        return jsonify({"external_url": url})
    except requests.exceptions.HTTPError as exc:
        error = exc.response.json()
        raise APIError(error.get("error") or exc.response.reason, exc.response.status_code)
    except PlaylistExportError as exc:
        raise APIError(str(exc), 502)
    except Exception as exc:
        current_app.logger.exception("Failed to export playlist to %s", service)
        raise APIError(f"Failed to export playlist to {service}: {str(exc)}", 500)
