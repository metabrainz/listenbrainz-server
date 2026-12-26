"""Validate live listen and deletion deliveries and store them in the event store."""
from contextlib import contextmanager
from uuid import UUID

from listenbrainz.clickhouse.ingestion import changes


MICROS_PER_DAY = changes.MICROS_PER_DAY
# The minimum Int64 is reserved for a user without a cutoff.
NO_CUTOFF = changes.NO_CUTOFF
DELETED_USER_HISTORY = "deleted_user_history_live"
EFFECTIVE = "effective_listens"
HISTORY = f"SELECT user_id, toNullable(toUnixTimestamp64Micro(max_created)) AS cutoff FROM {DELETED_USER_HISTORY} FINAL"


CREATE_USER_HISTORY = f"""
    CREATE TABLE IF NOT EXISTS {DELETED_USER_HISTORY} (
        user_id UInt32, max_created DateTime64(6, 'UTC')
    ) ENGINE = ReplacingMergeTree(max_created) ORDER BY user_id
"""
# FINAL applies pending replacements and excludes deleted listens even before a merge.
# A history deletion sets one cutoff for the whole user, hiding older listens without
# writing a delete per listen.
CREATE_EFFECTIVE = f"""
    CREATE OR REPLACE VIEW {EFFECTIVE} AS
    SELECT listened_at, created, user_id, recording_msid, {", ".join(changes.METADATA_COLUMNS)}
      FROM {changes.EVENTS} FINAL
      ANY LEFT JOIN ({HISTORY}) AS h USING (user_id)
     WHERE toUnixTimestamp64Micro(created) > ifNull(cutoff, toInt64({NO_CUTOFF}))
"""


def ensure_ingestion_schema(client):
    client.command(CREATE_USER_HISTORY)
    changes.create_change_tables(client)
    client.command(CREATE_EFFECTIVE)


class InvalidEvent(ValueError):
    """A malformed delivery. Storage and transport failures must be retried."""


@contextmanager
def _parse_delivery():
    try:
        yield
    except (KeyError, ValueError, TypeError, OverflowError) as error:
        raise InvalidEvent(str(error)) from error


def _event_id(event):
    event_id = event["event_id"]
    if type(event_id) is not int or not 0 < event_id < 2**64:
        raise ValueError("Expected a positive source event ID")
    return event_id


def _identity(row):
    if row.get("schema_version", 1) != 1:
        raise ValueError("Unsupported listen event schema")
    user = row["user_id"]
    created = row["created_us"]
    if type(user) is not int or not 0 <= user < 2**32:
        raise ValueError("Expected UInt32 user_id")
    if type(created) is not int or not NO_CUTOFF < created < 2**63:
        raise ValueError("Expected UTC microseconds in created_us")
    return user, created


def _listen_key(row):
    listened_at = row["listened_at_us"]
    if type(listened_at) is not int or not 0 <= listened_at // MICROS_PER_DAY <= 65535:
        raise ValueError("listened_at_us is outside the supported UTC date range")
    return listened_at, UUID(str(row["recording_msid"]))


def _metadata(row):
    artist, recording, release = row["artist_name"], row["recording_name"], row["release_name"]
    if not isinstance(artist, str) or not isinstance(recording, str):
        raise ValueError("Expected artist_name and recording_name strings")
    if release is not None and not isinstance(release, str):
        raise ValueError("Expected a string or null release_name")
    credit_id = row["artist_credit_id"]
    if credit_id is not None and (type(credit_id) is not int or not -(2**63) <= credit_id < 2**63):
        raise ValueError("Expected Int64 or null artist_credit_id")
    credits = row["artist_credit_mbids"]
    if not isinstance(credits, list):
        raise ValueError("Expected an array of artist_credit_mbids")
    release_mbid = row["release_mbid"]
    recording_mbid = row["recording_mbid"]
    # Deliveries queued before the source was added have none.
    source = row.get("listen_source", "")
    if not isinstance(source, str):
        raise ValueError("Expected a string listen_source")
    return (artist, credit_id, release, UUID(str(release_mbid)) if release_mbid is not None else None,
            recording, UUID(str(recording_mbid)) if recording_mbid is not None else None,
            [UUID(str(mbid)) for mbid in credits], source)


def insert_listens(client, rows):
    """Validate the entire delivery before writing any rows."""
    records = []
    with _parse_delivery():
        for row in rows:
            if row["kind"] != "listen":
                raise ValueError("Expected a listen event")
            _event_id(row)
            user, created = _identity(row)
            listened_at, msid = _listen_key(row)
            records.append((user, listened_at, msid, created, *_metadata(row)))
    changes.store_listens(client, records)


def insert_deletions(client, events):
    records = []
    histories = {}
    with _parse_delivery():
        for event in events:
            _event_id(event)
            kind = event["kind"]
            user, created = _identity(event)
            if kind == "delete_history":
                histories[user] = max(histories.get(user, NO_CUTOFF), created)
                continue
            if kind != "delete":
                raise ValueError(f"Unknown deletion kind {kind}")
            listened_at, msid = _listen_key(event)
            records.append((user, listened_at, msid, created))
    changes.store_deletions(client, records)
    if histories:
        client.insert(DELETED_USER_HISTORY, sorted(histories.items()), column_names=["user_id", "max_created"],
                      settings={"async_insert": 0})

