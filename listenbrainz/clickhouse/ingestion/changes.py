"""Store live listens and their deletions.

A listen instance is identified by its key and creation time. listen_stat_events is the live listen
store: it holds a listen row for each instance and a delete row, with only the identity, for each
deletion. Rows of an instance replace each other, and a delete row replaces its listen whichever
arrives first, so redelivered and reordered events are stored without checking what is already there.
"""
from itertools import groupby


MICROS_PER_DAY = 86_400_000_000
NO_CUTOFF = -(2**63)
USERS_PER_PARTITION = 65536
PARTITION = f"PARTITION BY intDiv(user_id, {USERS_PER_PARTITION})"

EVENTS = "listen_stat_events"
INSTANCE = "user_id, day, listened_at, recording_msid, created"
INSTANCE_COLUMNS = ("user_id", "listened_at", "recording_msid", "created")
PAYLOAD_COLUMNS = (*INSTANCE_COLUMNS, "artist_name", "artist_credit_id", "release_name", "release_mbid",
                   "recording_name", "recording_mbid", "artist_credit_mbids")
METADATA_COLUMNS = PAYLOAD_COLUMNS[4:]
# A delete row has the higher version, so it replaces its listen. FINAL leaves out deleted
# instances, and merges keep the delete row, so a listen that arrives later stays hidden.
CREATE_EVENTS = f"""
    CREATE TABLE IF NOT EXISTS {EVENTS} (
        user_id UInt32, listened_at DateTime64(6, 'UTC'), day Date MATERIALIZED toDate(listened_at),
        recording_msid UUID, created DateTime64(6, 'UTC'),
        deleted UInt8, version UInt8 MATERIALIZED deleted,
        artist_name String, artist_credit_id Nullable(Int64), artist_credit_mbids Array(UUID),
        release_name Nullable(String), release_mbid Nullable(UUID), recording_name String,
        recording_mbid Nullable(UUID)
    ) ENGINE = ReplacingMergeTree(version, deleted) {PARTITION} ORDER BY ({INSTANCE})
"""


def create_change_tables(client):
    client.command(CREATE_EVENTS)


def _insert(client, rows, columns, deleted):
    # One block per partition: ClickHouse rejects a block spanning more than 100 partitions by default.
    def partition(row):
        return row[0] // USERS_PER_PARTITION
    for _, block in groupby(sorted(rows, key=partition), key=partition):
        client.insert(EVENTS, [(deleted, *row) for row in block], column_names=["deleted", *columns],
                      settings={"async_insert": 0})


def store_listens(client, listens):
    """Store listens, each a payload in PAYLOAD_COLUMNS order."""
    _insert(client, listens, PAYLOAD_COLUMNS, deleted=0)


def store_deletions(client, instances):
    """Store a delete row for each (user, played, msid, created) instance."""
    _insert(client, instances, INSTANCE_COLUMNS, deleted=1)
