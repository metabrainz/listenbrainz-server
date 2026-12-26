"""Publishes ListenBrainz events to Synapse over RabbitMQ.

Publishing is best effort: it runs after the user's action is committed, so a failure is
logged and never reaches the caller.
"""

import functools
import logging
import time
from datetime import datetime, timezone

import orjson
from flask import current_app
from kombu import pools

import listenbrainz.db.user as db_user
import listenbrainz.db.user_relationship as db_user_relationship
from synapse_events.listenbrainz import (
    AccountStatusEvent, Actor, Artist, CritiqueBrainzReviewEvent, DataExportEvent, FollowEvent, ListenedRecording,
    ListensDeleteEvent, ListensImportEvent, ListensSyncEvent, NotificationEvent, Recording, ReleaseGroup, Review,
    Service,
)
from listenbrainz.db.model.review import CBReviewMetadata
from listenbrainz.db.msid_mbid_mapping import MsidMbidModel, fetch_track_metadata_for_items
from listenbrainz.rabbitmq import create_rabbitmq_connection
from listenbrainz.webserver import db_conn, listens_conn

logger = logging.getLogger(__name__)

TENANT_ID = "listenbrainz"
EXCHANGE = "events.ingest"
ROUTING_KEY = "event"
MAX_RECIPIENTS_PER_EVENT = 5000  # Synapse rejects larger events
PUBLISH_TIMEOUT_SECONDS = 2
SLOW_PUBLISH_SECONDS = 1.0

_producer_pool = None


def init_synapse_client(app) -> None:
    """Set up the producer pool. Publishing stays off without RABBITMQ_HOSTS or SYNAPSE_RABBITMQ_VHOST."""
    global _producer_pool
    vhost = app.config.get("SYNAPSE_RABBITMQ_VHOST")
    if not vhost or not app.config.get("RABBITMQ_HOSTS"):
        return
    # kombu connects on the first publish, so a RabbitMQ outage doesn't block startup.
    connection = create_rabbitmq_connection(
        {**app.config, "RABBITMQ_VHOST": vhost},
        connection_name="synapse-publisher",
        # The publish timeouts don't cover the socket, e.g. closing the channel after a timed-out confirm.
        connect_timeout=PUBLISH_TIMEOUT_SECONDS,
        transport_options={"confirm_publish": True, "read_timeout": PUBLISH_TIMEOUT_SECONDS,
                           "write_timeout": PUBLISH_TIMEOUT_SECONDS},
    )
    _producer_pool = pools.producers[connection]


def _best_effort(func):
    """Skip the publish, and the lookups that prepare it, when publishing is off; log any failure."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if _producer_pool is None:
            return
        try:
            func(*args, **kwargs)
        except Exception:
            logger.error("Failed to publish %s to Synapse", func.__name__, exc_info=True)
    return wrapper


@_best_effort
def publish_follow(follower: dict, followee: dict) -> None:
    payload: FollowEvent = {"actor": _actor(follower["musicbrainz_id"])}
    # Keyed on the pair and the day: following again after an unfollow notifies, but toggling can't notify more than once a day.
    day = datetime.now(timezone.utc).date().isoformat()
    _publish("follow", [followee["musicbrainz_row_id"]], payload, f"follow:{follower['id']}:{followee['id']}:{day}")


@_best_effort
def publish_notification(creator: dict, recipient: dict, message: str, event_id: int) -> None:
    payload: NotificationEvent = {"actor": _actor(creator["musicbrainz_id"]), "message": message}
    _publish("notification", [recipient["musicbrainz_row_id"]], payload, f"notification:{event_id}")


@_best_effort
def publish_cb_review(user: dict, review_id: str, review: CBReviewMetadata) -> None:
    reviewed = _REVIEWED_ENTITIES.get(review.entity_type)
    if reviewed is None:
        # CritiqueBrainz accepts more types than ListenBrainz shows; Synapse has no shape for those.
        return
    entity = reviewed(review.entity_id, review.name)
    if entity is None:
        logger.info("Not publishing cb_review:%s to Synapse: no artist name for recording %s", review_id, review.entity_id)
        return
    review_payload: Review = {"id": review_id}
    if review.rating:
        review_payload["rating"] = review.rating
    payload: CritiqueBrainzReviewEvent = {
        "actor": _actor(user["musicbrainz_id"]),
        "entity": entity,
        "review": review_payload,
    }
    _publish("cb_review", _followers(user), payload, f"cb_review:{review_id}")


def _reviewed_recording(mbid: str, name: str) -> Recording | None:
    """Synapse requires a recording's artist name, which only LB's metadata has; None without it."""
    item = fetch_track_metadata_for_items(listens_conn, [MsidMbidModel(recording_mbid=mbid)])[0]
    recording = _recording(item.track_metadata)
    if recording is None:
        return None
    return {**recording, "mbid": mbid, "url": f"{_root_url()}/track/{mbid}/"}


def _reviewed_release_group(mbid: str, name: str) -> ReleaseGroup:
    return {
        "type": "release_group",
        "mbid": mbid,
        "name": name,
        "url": f"{_root_url()}/album/{mbid}/",
        # Not every release group has a cover; the bell shows its icon when this doesn't load.
        "album_art_url": f"https://coverartarchive.org/release-group/{mbid}/front-250",
    }


def _reviewed_artist(mbid: str, name: str) -> Artist:
    return {"type": "artist", "mbid": mbid, "name": name, "url": f"{_root_url()}/artist/{mbid}/"}


# The entity types ListenBrainz lets users review, and how each is sent.
_REVIEWED_ENTITIES = {
    "recording": _reviewed_recording,
    "release_group": _reviewed_release_group,
    "artist": _reviewed_artist,
}


@_best_effort
def publish_recording_pin(user: dict, pin) -> None:
    _publish_recording("recording_pin", _followers(user), user, pin, pin.blurb_content, f"recording_pin:{pin.row_id}")


@_best_effort
def publish_recording_recommendation(user: dict, event) -> None:
    _publish_recording("recording_recommendation", _followers(user), user, event.metadata, None,
                       f"recording_recommendation:{event.id}")


@_best_effort
def publish_personal_recommendation(user: dict, event, usernames: list[str]) -> None:
    """usernames are the recipients; the stored event.metadata.users holds their user ids instead."""
    recipients = db_user.get_many_users_by_mb_id(db_conn, usernames).values()
    _publish_recording("personal_recording_recommendation", [r["musicbrainz_row_id"] for r in recipients],
                       user, event.metadata, event.metadata.blurb_content, f"personal_recording_recommendation:{event.id}")


@_best_effort
def publish_thanks(thanker: dict, thankee_id: int, item, metadata) -> None:
    """item is the pin or the recommendation's metadata that was thanked."""
    thankee = db_user.get(db_conn, thankee_id)
    # Keyed on what was thanked, so thanking the same event again doesn't notify again.
    key = f"thanks:{thanker['id']}:{metadata.original_event_type.value}:{metadata.original_event_id}"
    _publish_recording("thanks", [thankee["musicbrainz_row_id"]], thanker, item, metadata.blurb_content, key)


# Service names shown to users.
_SERVICE_NAMES = {
    "spotify": "Spotify",
    "lastfm": "Last.fm",
    "applemusic": "Apple Music",
    "listenbrainz": "ListenBrainz",
    "librefm": "Libre.fm",
    "maloja": "Maloja",
    "panoscrobbler": "Pano Scrobbler",
    "audioscrobbler": "Audioscrobbler",
    "spinitron": "Spinitron",
}


@_best_effort
def publish_sync_error(user: dict, service: str, reason: str, since: int) -> None:
    """Notify the user of an import error they must fix.

    user needs musicbrainz_id and musicbrainz_row_id. since is the unix time of the first error since the import
    last worked.
    """
    _publish_sync(user, service, "action_needed", f"{since}:action_needed:{reason}", reason)


@_best_effort
def publish_sync_token_expiring(user: dict, service: str, expires_at: int, stage: str) -> None:
    """Warn the user that their connection expires soon. stage is "1m" or "1w", so both reminders are sent."""
    _publish_sync(user, service, "warning", f"token_expiring:{stage}:{expires_at}", "token_expiring",
                  expires_at=expires_at)


def _publish_sync(user: dict, service: str, outcome: str, key: str, reason: str,
                  expires_at: int | None = None) -> None:
    payload: ListensSyncEvent = {"subject_id": service, "service": _service(service), "outcome": outcome,
                                 "reason": reason, "url": f"{_root_url()}/settings/music-services/details/"}
    if expires_at is not None:
        payload["expires_at"] = expires_at
    _publish("listens_sync", [user["musicbrainz_row_id"]], payload,
             f"listens_sync:{user['musicbrainz_row_id']}:{service}:{key}")


@_best_effort
def publish_listens_import(user_id: int, import_id: int, service: str, outcome: str, reason: str | None = None,
                           imported: int | None = None, skipped: int | None = None) -> None:
    payload: ListensImportEvent = {
        "subject_id": str(import_id),
        "service": _service(service),
        "outcome": outcome,
        "url": f"{_root_url()}/settings/import/",
    }
    if reason:
        payload["reason"] = reason
    if imported is not None:
        payload["counts"] = {"imported": imported, "skipped": skipped or 0}
    _publish_task("listens_import", user_id, payload)


@_best_effort
def publish_data_export(user_id: int, export_id: int, outcome: str, reason: str | None = None,
                        expires_at: int | None = None) -> None:
    payload: DataExportEvent = {"subject_id": str(export_id), "outcome": outcome,
                                "url": f"{_root_url()}/settings/export/"}
    if reason:
        payload["reason"] = reason
    if expires_at is not None:
        payload["expires_at"] = expires_at
    _publish_task("data_export", user_id, payload)


@_best_effort
def publish_listens_delete(user_id: int, task_id: int, outcome: str, reason: str | None = None) -> None:
    payload: ListensDeleteEvent = {"subject_id": str(task_id), "outcome": outcome}
    if reason:
        payload["reason"] = reason
    # Only a failed delete gets a link, to the page where the user can try again.
    if outcome == "failed":
        payload["url"] = f"{_root_url()}/settings/delete-listens/"
    _publish_task("listens_delete", user_id, payload)


@_best_effort
def publish_account_status(user: dict, paused: bool, contact_url: str) -> None:
    """Notify the user that an admin paused or unpaused their account. user needs musicbrainz_row_id."""
    outcome = "paused" if paused else "unpaused"
    payload: AccountStatusEvent = {"subject_id": "account", "outcome": outcome}
    if paused:
        payload["url"] = contact_url
    # The time keeps a later pause apart from this one.
    _publish("account_status", [user["musicbrainz_row_id"]], payload,
             f"account_status:{user['musicbrainz_row_id']}:{outcome}:{int(time.time())}")


def _service(service: str) -> Service:
    return {"id": service, "name": _SERVICE_NAMES.get(service, service)}


def _publish_task(event_type: str, user_id: int, payload: dict) -> None:
    """Publish the result of a user's background task. Each result is sent at most once per task."""
    user = db_user.get(db_conn, user_id)
    if user is None:
        return
    _publish(event_type, [user["musicbrainz_row_id"]], payload,
             f"{event_type}:{payload['subject_id']}:{payload['outcome']}")


def _followers(user: dict) -> list:
    return [f["musicbrainz_row_id"] for f in db_user_relationship.get_followers_of_user(db_conn, user["id"])]


def _publish_recording(event_type: str, recipients: list, actor: dict, item, blurb: str | None, key: str) -> None:
    if not recipients:
        return
    # Fetch into a copy: the caller's item is also the API response, which must not change.
    item = fetch_track_metadata_for_items(listens_conn, [item.copy()])[0]
    recording = _recording(item.track_metadata)
    if recording is None:
        logger.info("Not publishing %s to Synapse: no track or artist name for %s", key, item.recording_mbid or item.recording_msid)
        return
    payload = {"actor": _actor(actor["musicbrainz_id"]), "recording": recording}
    if blurb:
        payload["message"] = blurb
    _publish(event_type, recipients, payload, key)


def _root_url() -> str:
    return current_app.config["SERVER_ROOT_URL"].rstrip("/")


def _actor(username: str) -> Actor:
    return {"username": username, "url": f"{_root_url()}/user/{username}"}


def _recording(track_metadata: dict | None) -> ListenedRecording | None:
    """Synapse requires a track and an artist name; None when either is missing."""
    track_metadata = track_metadata or {}
    if not track_metadata.get("track_name") or not track_metadata.get("artist_name"):
        return None

    recording: ListenedRecording = {
        "type": "recording",
        "name": track_metadata["track_name"],
        "artist_name": track_metadata["artist_name"],
    }
    if track_metadata.get("release_name"):
        recording["release_name"] = track_metadata["release_name"]

    mapping = track_metadata.get("mbid_mapping") or {}
    if mapping.get("recording_mbid"):
        recording["mbid"] = mapping["recording_mbid"]
        recording["url"] = f"{_root_url()}/track/{mapping['recording_mbid']}/"
    album_art_url = _album_art_url(track_metadata)
    if album_art_url:
        recording["album_art_url"] = album_art_url
    return recording


def _album_art_url(track_metadata: dict | None) -> str | None:
    mapping = (track_metadata or {}).get("mbid_mapping") or {}
    if not mapping.get("caa_id") or not mapping.get("caa_release_mbid"):
        return None
    mbid = mapping["caa_release_mbid"]
    return f"https://archive.org/download/mbid-{mbid}/mbid-{mbid}-{mapping['caa_id']}_thumb250.jpg"


def _publish(event_type: str, recipients: list, payload: dict, key: str) -> None:
    recipients = list(dict.fromkeys(str(r) for r in recipients if r))
    if not recipients:
        return

    start = time.monotonic()
    with _producer_pool.acquire(block=True, timeout=PUBLISH_TIMEOUT_SECONDS) as producer:
        for n, i in enumerate(range(0, len(recipients), MAX_RECIPIENTS_PER_EVENT)):
            producer.publish(
                orjson.dumps({
                    "tenant_id": TENANT_ID,
                    "event_type": event_type,
                    "recipients": recipients[i:i + MAX_RECIPIENTS_PER_EVENT],
                    "payload": payload,
                    # Each chunk is its own event, so each needs its own key.
                    "idempotency_key": key if n == 0 else f"{key}:{n}",
                }),
                exchange=EXCHANGE,
                routing_key=ROUTING_KEY,
                content_type="application/json",
                delivery_mode=2,
                # A blocked broker must not hold the request.
                timeout=PUBLISH_TIMEOUT_SECONDS,
                confirm_timeout=PUBLISH_TIMEOUT_SECONDS,
            )

    duration = time.monotonic() - start
    if duration > SLOW_PUBLISH_SECONDS:
        logger.warning("Slow Synapse publish of %s: %.2fs", event_type, duration)
