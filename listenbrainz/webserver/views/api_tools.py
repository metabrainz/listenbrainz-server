import logging
from datetime import datetime, timezone
from typing import Dict, Tuple
from urllib.parse import urlparse

import bleach
import requests
from kombu.entity import PERSISTENT_DELIVERY_MODE
from more_itertools import chunked

import listenbrainz.webserver.rabbitmq_connection as rabbitmq_connection
import listenbrainz.webserver.redis_connection as redis_connection
import listenbrainz.db.user as db_user
import time
import orjson
import uuid
import sentry_sdk

from typing import NoReturn

from flask import current_app, jsonify, request

from listenbrainz.listenstore import LISTEN_MINIMUM_TS
from listenbrainz.webserver import API_LISTENED_AT_ALLOWED_SKEW, auth_db_connection
from listenbrainz.webserver.errors import APIServiceUnavailable, APIBadRequest, APIUnauthorized, \
    ListenValidationError

from listenbrainz.webserver.models import SubmitListenUserMetadata

logger = logging.getLogger(__name__)

#: Maximum overall listen size in bytes, to prevent egregious spamming.
MAX_LISTEN_SIZE = 10240

#: The maximum number of tags per listen.
MAX_TAGS_PER_LISTEN = 50

#: The maximum number of listens in a request.
MAX_LISTENS_PER_REQUEST = 1000

#: The maximum size of a payload in bytes. The same as MAX_LISTEN_SIZE * MAX_LISTENS_PER_REQUEST.
MAX_LISTEN_PAYLOAD_SIZE = MAX_LISTEN_SIZE * MAX_LISTENS_PER_REQUEST

#: The maximum length of a tag
MAX_TAG_SIZE = 64

#: The maximum length, in UTF-8 bytes, of a metadata field stored in an indexed
#: MessyBrainz column. PostgreSQL rejects B-tree index rows larger than ~2704 bytes.
MAX_STRING_SIZE = 2000

#: The maximum number of listens returned in a single GET request.
MAX_ITEMS_PER_GET = 1000

#: The default number of listens returned in a single GET request.
DEFAULT_ITEMS_PER_GET = 25

#: The max permitted value of duration field - 24 days
MAX_DURATION_LIMIT = 24 * 24 * 60 * 60

#: The max permitted value of duration_ms field - 24 days
MAX_DURATION_MS_LIMIT = MAX_DURATION_LIMIT * 1000

MAX_ITEMS_PER_MESSYBRAINZ_LOOKUP = 100

MAX_LISTENS_PER_RMQ_MESSAGE = 100  # internal limit on number of listens per RMQ message to avoid timeouts in listen writer


# Define the values for types of listens
LISTEN_TYPE_SINGLE = 1
LISTEN_TYPE_IMPORT = 2
LISTEN_TYPE_PLAYING_NOW = 3


def insert_payload(payload, user: SubmitListenUserMetadata, listen_type=LISTEN_TYPE_IMPORT):
    """ Convert the payload into augmented listens then submit them.
        Returns: augmented_listens
    """
    augmented_listens = _get_augmented_listens(payload, user)
    _send_listens_to_queue(listen_type, augmented_listens)
    return augmented_listens


def _lookup_recording_mbid_for_playing_now(track_metadata):
    """Look up a recording MBID from track metadata when not explicitly provided."""
    artist_name = track_metadata.get('artist_name')
    track_name = track_metadata.get('track_name')
    release_name = track_metadata.get('release_name')
    if not artist_name or not track_name:
        return None

    from datasethoster import RequestSource
    from listenbrainz.labs_api.labs.api.artist_credit_recording_lookup import (
        ArtistCreditRecordingLookupInput,
        ArtistCreditRecordingLookupQuery,
    )
    from listenbrainz.labs_api.labs.api.artist_credit_recording_release_lookup import (
        ArtistCreditRecordingReleaseLookupInput,
        ArtistCreditRecordingReleaseLookupQuery,
    )

    if release_name:
        release_params = [
            ArtistCreditRecordingReleaseLookupInput(
                artist_credit_name=artist_name,
                recording_name=track_name,
                release_name=release_name,
            )
        ]
        results = ArtistCreditRecordingReleaseLookupQuery(debug=False).fetch(
            release_params, RequestSource.json_post
        )
        if results and results[0].recording_mbid:
            return str(results[0].recording_mbid)

    params = [
        ArtistCreditRecordingLookupInput(
            artist_credit_name=artist_name,
            recording_name=track_name,
        )
    ]
    results = ArtistCreditRecordingLookupQuery(debug=False).fetch(
        params, RequestSource.json_post
    )
    if results and results[0].recording_mbid:
        return str(results[0].recording_mbid)
    return None


def _lookup_playing_now_duration(track_metadata):
    """Resolve track duration in seconds from MusicBrainz metadata when omitted."""
    additional_info = track_metadata.get('additional_info') or {}
    explicit_recording_mbid = additional_info.get('recording_mbid')
    recording_mbid = explicit_recording_mbid
    if not recording_mbid:
        recording_mbid = _lookup_recording_mbid_for_playing_now(track_metadata)
    if not recording_mbid:
        return None

    from listenbrainz.webserver.views.metadata_api import fetch_metadata

    metadata = fetch_metadata([str(recording_mbid)], [])
    recording = metadata.get(str(recording_mbid), {}).get('recording') or {}
    length_ms = recording.get('length')
    if isinstance(length_ms, (int, float)) and not isinstance(length_ms, bool) and length_ms > 0:
        duration_sec = int(length_ms // 1000)
        if duration_sec > 0:
            # Name-based lookups can match a shorter studio version when a longer live version is playing,
            # so never expire sooner than PLAYING_NOW_MAX_DURATION unless an explicit recording_mbid was given.
            if not explicit_recording_mbid:
                return max(duration_sec, current_app.config['PLAYING_NOW_MAX_DURATION'])
            return duration_sec
    return None


def handle_playing_now(listen):
    """ Check that the listen doesn't already exist in redis and put it in
    there if it isn't.

    Returns:
        listen if new playing now listen, None otherwise
    """
    old_playing_now = redis_connection._redis.get_playing_now(listen['user_id'])

    track_metadata = listen['track_metadata']
    if old_playing_now and \
            listen['track_metadata']['track_name'] == old_playing_now.data['track_name'] and \
            listen['track_metadata']['artist_name'] == old_playing_now.data['artist_name']:
        return None

    listen_timeout = None
    if 'additional_info' in track_metadata:
        additional_info = track_metadata['additional_info']
        if additional_info.get('duration') is not None:
            listen_timeout = additional_info['duration']
        elif additional_info.get('duration_ms') is not None:
            listen_timeout = additional_info['duration_ms'] // 1000
    if listen_timeout is None:
        try:
            listen_timeout = _lookup_playing_now_duration(track_metadata)
        except Exception:
            logger.warning("Failed to look up duration for playing_now listen", exc_info=True)
    if listen_timeout is None:
        listen_timeout = current_app.config['PLAYING_NOW_MAX_DURATION']
    redis_connection._redis.put_playing_now(listen['user_id'], listen, listen_timeout)
    return listen


def _send_listens_to_queue(listen_type, listens):
    submit = []
    for listen in listens:
        if listen_type == LISTEN_TYPE_PLAYING_NOW:
            try:
                listen = handle_playing_now(listen)
                if listen:
                    submit.append(listen)
            except Exception:
                current_app.logger.error("Redis rpush playing_now write error: ", exc_info=True)
                raise APIServiceUnavailable("Cannot record playing_now at this time.")
        else:
            submit.append(listen)

    if submit:
        if listen_type == LISTEN_TYPE_PLAYING_NOW:
            exchange = rabbitmq_connection.PLAYING_NOW_EXCHANGE
            # playing_now is fire-and-forget: it is fine for the message to be dropped
            # if no dispatcher is listening, so we only declare the exchange and don't
            # require the message to be routable.
            declare = [exchange]
            mandatory = False
        else:
            exchange = rabbitmq_connection.INCOMING_EXCHANGE
            # Declaring the queue also declares the incoming exchange and binds the two,
            # so any producer (web, api_compat, spotify/lastfm importers, ...) guarantees
            # the queue exists and is bound before publishing. Together with mandatory and
            # the connection's publisher confirms this prevents silently dropping listens
            # into an unrouted fanout exchange. kombu's maybe_declare caches the
            # declaration per connection, so this is cheap after the first publish.
            declare = [rabbitmq_connection.INCOMING_QUEUE]
            mandatory = True

        for chunk in chunked(submit, MAX_LISTENS_PER_RMQ_MESSAGE):
            publish_data_to_queue(chunk, exchange, declare=declare, mandatory=mandatory)


def _raise_error_if_has_unicode_null(value, listen):
    if isinstance(value, str) and '\x00' in value:
        raise APIBadRequest("{} contains a unicode null".format(value), listen)


def check_for_unicode_null_recursively(listen: Dict):
    """ Checks for unicode null in all items in the dict, including inside
    nested dicts and lists."""
    for key, value in listen.items():
        if isinstance(value, dict):
            check_for_unicode_null_recursively(value)
        elif isinstance(value, list):
            for item in value:
                _raise_error_if_has_unicode_null(item, listen)
        else:
            _raise_error_if_has_unicode_null(value, listen)


def validate_listen(listen: Dict, listen_type) -> Dict:
    """Make sure that required keys are present, filled out and not too large.
    Also, check all keys for absence of unicode null which cannot be
    inserted into Postgres. The function may also mutate listens
    in place if needed."""

    if listen is None:
        raise ListenValidationError("Listen is empty and cannot be validated.")
    if not isinstance(listen, dict):
        raise ListenValidationError("Listen must be an object.")

    if listen_type in (LISTEN_TYPE_SINGLE, LISTEN_TYPE_IMPORT):
        validate_listened_at(listen)

        if "track_metadata" not in listen:
            raise ListenValidationError("JSON document must contain the key track_metadata"
                                        " at the top level.", listen)

        if set(listen) - {"listened_at", "track_metadata"}:
            raise ListenValidationError("JSON document may only contain listened_at and "
                                        "track_metadata top level keys", listen)

        # check that listened_at value is greater than last.fm founding year.
        if listen['listened_at'] < LISTEN_MINIMUM_TS:
            raise ListenValidationError("Value for key listened_at is too low. listened_at timestamp "
                                        "should be greater than 1033410600 (2002-10-01 00:00:00 UTC).", listen)

    elif listen_type == LISTEN_TYPE_PLAYING_NOW:
        if "listened_at" in listen:
            raise ListenValidationError("JSON document must not contain listened_at while submitting"
                                        " playing_now.", listen)

        if "track_metadata" not in listen:
            raise ListenValidationError("JSON document must contain the key track_metadata"
                                        " at the top level.", listen)

        if len(listen) > 1:
            raise ListenValidationError("JSON document may only contain track_metadata as top level"
                                        " key when submitting playing_now.", listen)

    if listen["track_metadata"] is None:
        raise ListenValidationError("JSON document may not have track_metadata with null value.", listen)
    if not isinstance(listen["track_metadata"], dict):
        raise ListenValidationError("track_metadata must be an object.", listen)

    # Basic metadata
    validate_basic_metadata(listen, "track_name")
    validate_basic_metadata(listen, "artist_name")
    validate_basic_metadata(listen, "release_name", required=False)

    if 'additional_info' in listen['track_metadata']:
        if not isinstance(listen['track_metadata']['additional_info'], dict):
            raise ListenValidationError("track_metadata.additional_info must be an object.", listen)

        # Tags
        if 'tags' in listen['track_metadata']['additional_info']:
            tags = listen['track_metadata']['additional_info']['tags']
            if not isinstance(tags, list):
                raise ListenValidationError("track_metadata.additional_info.tags must be an array.", listen)
            if len(tags) > MAX_TAGS_PER_LISTEN:
                raise ListenValidationError("JSON document may not contain more than %d items in "
                                            "track_metadata.additional_info.tags." % MAX_TAGS_PER_LISTEN, listen)
            for tag in tags:
                if not isinstance(tag, str):
                    raise ListenValidationError("track_metadata.additional_info.tags entries must be strings.", listen)
                if len(tag) > MAX_TAG_SIZE:
                    raise ListenValidationError("JSON document may not contain track_metadata.additional_info.tags "
                                                "longer than %d characters." % MAX_TAG_SIZE, listen)

        # the listen writer stores str(track_number) in MessyBrainz
        track_number = listen['track_metadata']['additional_info'].get('track_number')
        if track_number and len(str(track_number).encode('utf-8')) > MAX_STRING_SIZE:
            raise ListenValidationError("field track_metadata.additional_info.track_number is too long, must be at "
                                        f"most {MAX_STRING_SIZE} bytes.", listen)

        # if both duration and duration_ms are given and valid, an error will be raised.
        if 'duration' in listen['track_metadata']['additional_info'] and 'duration_ms' in listen['track_metadata']['additional_info']:
            raise ListenValidationError("JSON document should not contain both duration and duration_ms.", listen)
        # check duration validity
        validate_duration_field(listen, "duration", MAX_DURATION_LIMIT)
        validate_duration_field(listen, "duration_ms", MAX_DURATION_MS_LIMIT)

        # if both duration_played and duration_played_ms are given and valid, an error will be raised.
        if (
            'duration_played' in listen['track_metadata']['additional_info']
            and 'duration_played_ms' in listen['track_metadata']['additional_info']
        ):
            raise ListenValidationError("JSON document should not contain both duration_played and duration_played_ms.", listen)
        # check duration_played validity
        validate_duration_field(listen, "duration_played", MAX_DURATION_LIMIT)
        validate_duration_field(listen, "duration_played_ms", MAX_DURATION_MS_LIMIT)

        # MBIDs, both of the mbid validation methods mutate the listen payload if needed.
        single_mbid_keys = ['release_mbid', 'recording_mbid', 'release_group_mbid', 'track_mbid']
        for key in single_mbid_keys:
            validate_single_mbid_field(listen, key)
        multiple_mbid_keys = ['artist_mbids', 'work_mbids']
        for key in multiple_mbid_keys:
            validate_multiple_mbids_field(listen, key)

    # monitor performance of unicode null check because it might be a potential bottleneck
    with sentry_sdk.start_span(op="null check", name="check for unicode null in submitted listen json"):
        # If unicode null is present in the listen, postgres will raise an
        # error while trying to insert it. hence, reject such listens.
        check_for_unicode_null_recursively(listen)

    return listen


def validate_basic_metadata(listen, key, required=True):
    if key in listen["track_metadata"]:
        if not isinstance(listen["track_metadata"][key], str):
            raise ListenValidationError(f"track_metadata.{key} must be a single string.", listen)

        listen['track_metadata'][key] = listen['track_metadata'][key].strip()
        if len(listen['track_metadata'][key]) == 0:
            if required:
                raise ListenValidationError(f"field track_metadata.{key} is empty.", listen)
            del listen['track_metadata'][key]
        elif len(listen['track_metadata'][key].encode('utf-8')) > MAX_STRING_SIZE:
            raise ListenValidationError(f"field track_metadata.{key} is too long, must be at most "
                                        f"{MAX_STRING_SIZE} bytes.", listen)
    elif required:
        raise ListenValidationError(f"JSON document does not contain required field track_metadata.{key}.", listen)


def is_valid_uuid(u):
    if u is None:
        return False
    try:
        u = uuid.UUID(u)
        return True
    except (AttributeError, ValueError):
        return False


def _get_augmented_listens(payload, user: SubmitListenUserMetadata):
    """ Converts the payload to augmented list after adding user_id and user_name attributes """
    for listen in payload:
        listen['user_id'] = user.user_id
        listen['user_name'] = user.musicbrainz_id
    return payload


def log_raise_400(msg, data="") -> NoReturn:
    """ Helper function for logging issues with request data and showing error page.
        Logs the message and data, raises BadRequest exception which shows 400 Bad
        Request to the user.
    """

    if isinstance(data, dict):
        data = orjson.dumps(data).decode("utf-8")

    current_app.logger.debug("BadRequest: %s\nJSON: %s" % (msg, data))
    raise APIBadRequest(msg)


def validate_duration_field(listen, key, max_value):
    """ Check that the duration field is valid positive integer but less than the max permitted value """
    additional_info = listen["track_metadata"]["additional_info"]
    if key in additional_info:
        duration = additional_info[key]
        try:
            # the listen submission docs say we accept only integers for duration fields, but the current validation
            # also allows strings if those are convertible to integers. we need this to work around api_compat quirks.
            # see commit message for details.
            value = int(float(duration))
            if value <= 0:
                raise ListenValidationError(f"Value for {key} is invalid, should be a positive integer.", listen)
            if value > max_value:
                raise ListenValidationError(f"Value for {key} is too large, max permitted value is {max_value}", listen)
            additional_info[key] = value
        except (ValueError, TypeError, OverflowError):
            # OverflowError: int() of an infinite float, e.g. "inf" or "1e400"
            raise ListenValidationError(f"Value for {key} is invalid, should be a positive integer.", listen)


def validate_single_mbid_field(listen, key):
    """ Verify that mbid if present in the listen with given key is valid.
    A ValidationError is raised for invalid values of mbids.

    NOTE: If the mbid at the key is None or "", the key is dropped without
     raising an error.

    Args:
        listen: listen data
        key: the key whose mbid is to be validated
    """
    if key in listen['track_metadata']['additional_info']:
        mbid = listen['track_metadata']['additional_info'][key]
        if not mbid:  # the mbid field is None or "", hence drop the field and return
            del listen['track_metadata']['additional_info'][key]
            return

        if not is_valid_uuid(mbid):  # if the mbid is invalid raise an error
            raise ListenValidationError("%s MBID format invalid." % (key,), listen)


def validate_multiple_mbids_field(listen, key):
    """ Verify that all the mbids in the list if present in the listen with
    given key are valid. An ValidationError error is raised for if any mbid is
    invalid.

    NOTE: If an mbid in the list is None or "", it is dropped from the list
    without an error. If the key is an empty list or None, it is dropped
    without raising an error.

    Args:
        listen: listen data
        key: the key whose mbids is to be validated
    """
    if key in listen['track_metadata']['additional_info']:
        mbids = listen['track_metadata']['additional_info'][key]
        if not mbids:  # Preserve the existing cleanup of empty values.
            del listen['track_metadata']['additional_info'][key]
            return
        if not isinstance(mbids, list):
            raise ListenValidationError(f"track_metadata.additional_info.{key} must be an array.", listen)

        mbids = [x for x in mbids if x]  # drop None and "" from list of mbids if any

        for mbid in mbids:
            if not isinstance(mbid, str) or not is_valid_uuid(mbid):
                raise ListenValidationError("%s MBID format invalid." % (key,), listen)

        listen['track_metadata']['additional_info'][key] = mbids  # set the filtered in the listen payload


def validate_listened_at(listen):
    """ Raises an error if the listened_at timestamp is invalid. The timestamp is invalid
    if it is lower than the minimum acceptable timestamp or if its in future beyond
    tolerable skew.

    Args:
        listen: the listen to be validated
    """
    if "listened_at" not in listen:
        raise ListenValidationError("JSON document must contain the key listened_at at the top level.", listen)

    try:
        listen["listened_at"] = int(listen["listened_at"])
    except (ValueError, TypeError):
        raise ListenValidationError("JSON document must contain an int value for listened_at.", listen)

    # raise error if timestamp is too high
    # in order to make up for possible clock skew, we allow
    # timestamps to be one hour ahead of server time
    if listen["listened_at"] >= int(time.time()) + API_LISTENED_AT_ALLOWED_SKEW:
        raise ListenValidationError("Value for key listened_at is too high.", listen)

    if listen["listened_at"] < LISTEN_MINIMUM_TS:
        raise ListenValidationError("Value for key listened_at is too low. listened_at timestamp "
                                    "should be greater than 1033410600 (2002-10-01 00:00:00 UTC).", listen)


def publish_data_to_queue(data, exchange, declare, mandatory=False):
    """ Publish specified data to the specified exchange.

    Args:
        data: the data to be published
        exchange: the exchange to publish to
        declare: the list of entities (exchanges/queues) to declare before publishing.
            Declaring a queue also declares its exchange and binding, ensuring the
            message is routable.
        mandatory: if True, ask the broker to return the message if it cannot be routed
            to any queue. Combined with the connection's publisher confirms, this surfaces
            lost listens instead of silently dropping them.
    """
    try:
        with rabbitmq_connection.rabbitmq.acquire(block=True, timeout=60) as producer:
            producer.publish(
                exchange=exchange,
                routing_key='',
                body=orjson.dumps(data),
                delivery_mode=PERSISTENT_DELIVERY_MODE,
                mandatory=mandatory,
                retry=True,
                retry_policy={"max_retries": 5},
                declare=declare
            )
    except Exception:
        current_app.logger.error("Cannot publish to rabbitmq channel:", exc_info=True)
        raise APIServiceUnavailable("Cannot submit listens to queue, please try again later.")


def get_non_negative_param(param, default=None):
    """ Gets the value of a request parameter, validating that it is non-negative

    Args:
        param (str): the parameter to get
        default: the value to return if the parameter doesn't exist in the request
    """
    value = request.args.get(param, default)
    if value is not None:
        try:
            value = int(value)
        except ValueError:
            raise APIBadRequest("'{}' should be a non-negative integer".format(param))

        if value < 0:
            raise APIBadRequest("'{}' should be a non-negative integer".format(param))
    return value


def get_positive_param(param, default=None):
    """ Gets the value of a request parameter, validating that it is a positive integer (> 0).

    Args:
        param (str): the parameter to get
        default: the value to return if the parameter doesn't exist in the request
    """
    value = request.args.get(param, default)
    if value is not None:
        try:
            value = int(value)
        except ValueError:
            raise APIBadRequest("'{}' should be a positive integer".format(param))

        if value <= 0:
            raise APIBadRequest("'{}' should be a positive integer".format(param))
    return value


def parse_param_list(params: str) -> list:
    """ Splits a string of comma separated values into a list """
    param_list = []
    for param in params.split(","):
        param = param.strip()
        if not param:
            continue
        param_list.append(param)

    return param_list


def _parse_int_arg(name, default=None):
    value = request.args.get(name)
    if value:
        try:
            return int(value)
        except ValueError:
            raise APIBadRequest("Invalid %s argument: %s" % (name, value))
    else:
        return default


def _parse_bool_arg(name, default=None):
    value = request.args.get(name)
    if value:
        if value.lower() == "true":
            return True
        elif value.lower() == "false":
            return False
        else:
            raise APIBadRequest("Invalid %s argument: %s" % (name, value))
    else:
        return default


def _parse_datetime_arg(name, default=None):
    value = request.args.get(name)
    if value is not None:
        try:
            return datetime.fromtimestamp(int(value), timezone.utc)
        except (ValueError, TypeError, OverflowError, OSError):
            # OverflowError / OSError: timestamps beyond what the platform's time_t can hold
            raise APIBadRequest("Incorrect %s timestamp argument: %s" % (name, value))
    else:
        return default


def _validate_get_endpoint_params() -> Tuple[int, int, int]:
    """ Validates parameters for listen GET endpoints like /username/listens and /username/feed/events

    Returns a tuple of integers: (min_ts, max_ts, count)
    """
    max_ts = _parse_int_arg("max_ts")
    min_ts = _parse_int_arg("min_ts")

    if max_ts and min_ts and max_ts <= min_ts:
        log_raise_400("max_ts should be greater than min_ts")

    # Validate requested listen count is positive
    count = min(
        _parse_int_arg("count", DEFAULT_ITEMS_PER_GET),
        MAX_ITEMS_PER_GET
    )
    if count < 0:
        log_raise_400("Number of items requested should be positive")

    return min_ts, max_ts, count


def _validate_get_listens_endpoint_params() -> Tuple[datetime, datetime, int]:
    """ Validates parameters for /listens endpoint"""
    max_ts = _parse_datetime_arg("max_ts")
    min_ts = _parse_datetime_arg("min_ts")

    if max_ts and min_ts and max_ts <= min_ts:
        log_raise_400("max_ts should be greater than min_ts")

    # Validate requested listen count is positive
    count = min(
        _parse_int_arg("count", DEFAULT_ITEMS_PER_GET),
        MAX_ITEMS_PER_GET
    )
    if count < 0:
        log_raise_400("Number of items requested should be positive")

    return min_ts, max_ts, count


def validate_auth_header(*, optional: bool = False, fetch_email: bool = False, scopes: list[str] = None):
    """ Examine the current request headers for an Authorization: Token <uuid>
        header that identifies a LB user and then load the corresponding user
        object from the database and return it, if successful. Otherwise raise
        APIUnauthorized() exception.

    Args:
        optional: If the optional flag is given, do not raise an exception
            if the Authorization header is not set.
        fetch_email: if True, include email in the returned dict
        scopes: the scopes the access token is required to have access to
    """
    auth_token = request.headers.get("Authorization")
    if not auth_token:
        if optional:
            return None
        raise APIUnauthorized("You need to provide an Authorization header.")

    try:
        auth_token = auth_token.split(" ")[1]
    except IndexError:
        raise APIUnauthorized("Provided Authorization header is invalid.")

    if auth_token.startswith("meba_"):
        try:
            response = requests.post(
                current_app.config["OAUTH_INTROSPECTION_URL"],
                data={
                    "client_id": current_app.config["OAUTH_CLIENT_ID"],
                    "client_secret": current_app.config["OAUTH_CLIENT_SECRET"],
                    "token": auth_token,
                    "token_type_hint": "access_token",
                }
            )
            token = response.json()
        except requests.exceptions.RequestException:
            logger.error("Error while trying to introspect token:", exc_info=True)
            raise APIServiceUnavailable("Something is wrong. Please try again later.")

        if not token["active"] or datetime.fromtimestamp(token["expires_at"]) < datetime.now():
            raise APIUnauthorized("Invalid access token.")

        if scopes:
            token_scopes = token["scope"]
            for scope in scopes:
                if scope not in token_scopes:
                    raise APIUnauthorized("Insufficient scope.")

        # The introspection response identifies the user with the numeric
        # MetaBrainz account id in "sub" and carries the MusicBrainz username in
        # "username". get_by_mb_id() matches against the musicbrainz_id column,
        # so it needs the username.
        username = token.get("username")
        if not username:
            raise APIUnauthorized("Invalid authorization token.")
        with auth_db_connection() as conn:
            user = db_user.get_by_mb_id(conn, username, fetch_email=fetch_email)
    else:
        with auth_db_connection() as conn:
            user = db_user.get_by_token(conn, auth_token, fetch_email=fetch_email)

    if user is None:
        raise APIUnauthorized("Invalid authorization token.")

    return user


def _allow_metabrainz_domains(tag, name, value):
    """A bleach attribute cleaner for <a> tags that only allows hrefs to point
    to metabrainz-controlled domains"""

    metabrainz_domains = ["acousticbrainz.org", "critiquebrainz.org", "listenbrainz.org",
                          "metabrainz.org", "musicbrainz.org"]

    if name == "rel":
        return True
    elif name == "href":
        p = urlparse(value)
        return (not p.netloc) or p.netloc in metabrainz_domains
    else:
        return False


def _filter_description_html(description):
    ok_tags = [u"a", u"strong", u"b", u"em", u"i", u"u", u"ul", u"li", u"p", u"br"]
    return bleach.clean(description, tags=ok_tags, attributes={"a": _allow_metabrainz_domains}, strip=True)


def ensure_user_token_for_expensive_endpoint():
    """ Ensure that the user is passing an auth header for expensive endpoints
        like /popularity, /lb-radio, etc.
    """
    try:
        validate_auth_header()
    except APIUnauthorized:
        raise APIUnauthorized("Due to bad actors and AI scrapers causing undue traffic on our sites, "
                              "you need to provide an Auth token for this endpoint. Sorry for this mess.")
