"""Store live listens and deletions independently of the ClickHouse dump tables."""
from contextlib import contextmanager
from uuid import UUID


MICROS_PER_DAY = 86_400_000_000
USERS_PER_PARTITION = 65536
MAX_PARTITIONS_PER_BLOCK = 100
# The minimum Int64 is reserved for a user without a cutoff.
NO_CUTOFF = -(2**63)
LISTEN_COLUMNS = (
    "operation", "user_id", "listened_at", "recording_msid", "created", "artist_name", "artist_credit_id",
    "release_name", "release_mbid", "recording_name", "recording_mbid", "artist_credit_mbids",
)
METADATA_COLUMNS = LISTEN_COLUMNS[5:]
LISTENS = "listens_live"
DELETED_USER_HISTORY = "deleted_user_history_live"
EFFECTIVE = "effective_listens"
HISTORY = f"SELECT user_id, toNullable(toUnixTimestamp64Micro(max_created)) AS cutoff FROM {DELETED_USER_HISTORY} FINAL"


# Store an exact delete with the same key and creation time as the listen it removes.
CREATE_LISTENS = f"""
    CREATE TABLE IF NOT EXISTS {LISTENS} (
        operation Enum8('listen'=0, 'delete'=1),
        user_id UInt32, listened_at DateTime64(6, 'UTC'), recording_msid UUID, created DateTime64(6, 'UTC'),
        artist_name String, artist_credit_id Nullable(Int64), release_name Nullable(String),
        release_mbid Nullable(UUID), recording_name String, recording_mbid Nullable(UUID),
        artist_credit_mbids Array(UUID),
        created_us Int64 ALIAS toUnixTimestamp64Micro(created),
        listened_at_us Int64 ALIAS toUnixTimestamp64Micro(listened_at),
        day Date MATERIALIZED toDate(listened_at),
        -- Start the timestamp range at zero so dates before 1970 sort first.
        created_rank UInt256 ALIAS toInt128(created_us) + {2**63},
        metadata_hash UInt128 ALIAS reinterpretAsUInt128(sipHash128(tuple({", ".join(METADATA_COLUMNS)}))),
        -- Newer submissions win. At the same creation time, a delete wins over a listen.
        -- If two copies of the same listen have different metadata, the hash picks a consistent winner.
        version UInt256 MATERIALIZED
            bitShiftLeft(bitShiftLeft(created_rank, 1) + toUInt8(operation), 128) + metadata_hash
    ) ENGINE = ReplacingMergeTree(version)
    PARTITION BY intDiv(user_id, {USERS_PER_PARTITION}) ORDER BY (user_id, day, listened_at, recording_msid)
"""
CREATE_USER_HISTORY = f"""
    CREATE TABLE IF NOT EXISTS {DELETED_USER_HISTORY} (
        user_id UInt32, max_created DateTime64(6, 'UTC')
    ) ENGINE = ReplacingMergeTree(max_created) ORDER BY user_id
"""
# This view reads the winning row for each key. A history delete sets one cutoff
# for the whole user, so we can hide older listens without writing a delete per key.
# A retry inserts another physical row. Aggregates that count every insert would
# count that play twice, so compute totals from the surviving listens.
CREATE_EFFECTIVE = f"""
    CREATE VIEW IF NOT EXISTS {EFFECTIVE} AS
    SELECT listened_at, created, user_id, recording_msid, {", ".join(METADATA_COLUMNS)}
      FROM (SELECT * FROM {LISTENS} FINAL) AS l
      ANY LEFT JOIN ({HISTORY}) AS h USING (user_id)
     WHERE operation != 'delete' AND toUnixTimestamp64Micro(created) > ifNull(cutoff, toInt64({NO_CUTOFF}))
"""


def ensure_ingestion_schema(client):
    client.command(CREATE_LISTENS)
    client.command(CREATE_USER_HISTORY)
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


def _partition_batches(rows, user_column):
    # ClickHouse rejects a block spanning more than 100 partitions by default.
    partitions = set()
    batch = []
    for row in rows:
        partition = row[user_column] // USERS_PER_PARTITION
        if partition not in partitions and len(partitions) == MAX_PARTITIONS_PER_BLOCK:
            yield batch
            partitions.clear()
            batch = []
        batch.append(row)
        partitions.add(partition)
    if batch:
        yield batch


def _store_listens(client, records):
    for batch in _partition_batches(records, user_column=1):
        client.insert(LISTENS, batch, column_names=LISTEN_COLUMNS, settings={"async_insert": 0})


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
    return (artist, credit_id, release, UUID(str(release_mbid)) if release_mbid is not None else None,
            recording, UUID(str(recording_mbid)) if recording_mbid is not None else None,
            [UUID(str(mbid)) for mbid in credits])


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
            records.append(("listen", user, listened_at, msid, created, *_metadata(row)))
    _store_listens(client, records)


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
            records.append((kind, user, listened_at, msid, created, "", None, None, None, "", None, []))
    _store_listens(client, records)
    if histories:
        client.insert(DELETED_USER_HISTORY, sorted(histories.items()), column_names=["user_id", "max_created"],
                      settings={"async_insert": 0})
