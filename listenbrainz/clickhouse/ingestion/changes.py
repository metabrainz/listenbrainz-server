"""Store live listens and their deletions.

A listen instance is identified by its key and creation time. listen_stat_events is the live listen
store: it holds a listen row for each instance and a delete row, with only the identity, for each
deletion. Rows of an instance replace each other, and a delete row replaces its listen whichever
arrives first, so redelivered and reordered events are stored without checking what is already there.

No event is redelivered after REDELIVERY_WINDOW, so trim() then removes deleted listens with their
delete rows.

The ClickHouse query worker calls the notification and trim functions from its jobs. It runs one job at
a time, so the stats epoch cannot advance while a job writes notifications.
"""
from itertools import groupby

from listenbrainz.clickhouse.query_worker.listens.import_state import STATS_EPOCH, get_import_state


MICROS_PER_DAY = 86_400_000_000
NO_CUTOFF = -(2**63)
USERS_PER_PARTITION = 65536
PARTITION = f"PARTITION BY intDiv(user_id, {USERS_PER_PARTITION})"
# The longest a listen or deletion can take to reach the writer, including the outbox relay's
# retention of published events and any backlog in RabbitMQ or the mapper.
REDELIVERY_WINDOW = 30

EVENTS = "listen_stat_events"
INSTANCE = "user_id, day, listened_at, recording_msid, created"
INSTANCE_COLUMNS = ("user_id", "listened_at", "recording_msid", "created")
METADATA_COLUMNS = ("artist_name", "artist_credit_id", "release_name", "release_mbid",
                    "recording_name", "recording_mbid", "artist_credit_mbids")
PAYLOAD_COLUMNS = INSTANCE_COLUMNS + METADATA_COLUMNS

# A deletion (2) wins even if its listen arrives later. A live listen (1) keeps its
# mapping over a backfilled copy (0) whichever is stored first.
EVENT_VERSION = "version UInt8 MATERIALIZED if(deleted, 2, if(backfilled, 0, 1))"
CREATE_EVENTS = f"""
    CREATE TABLE IF NOT EXISTS {EVENTS} (
        user_id UInt32, listened_at DateTime64(6, 'UTC'), day Date MATERIALIZED toDate(listened_at),
        recording_msid UUID, created DateTime64(6, 'UTC'),
        deleted UInt8, backfilled UInt8 DEFAULT 0, {EVENT_VERSION},
        artist_name String, artist_credit_id Nullable(Int64), artist_credit_mbids Array(UUID),
        release_name Nullable(String), release_mbid Nullable(UUID), recording_name String,
        recording_mbid Nullable(UUID), inserted_at DateTime DEFAULT now(),
        -- Finds the recently stored rows without reading whole parts.
        INDEX inserted_at_index inserted_at TYPE minmax GRANULARITY 1
    ) ENGINE = ReplacingMergeTree(version, deleted) {PARTITION} ORDER BY ({INSTANCE})
"""


def create_change_tables(client):
    client.command(CREATE_EVENTS)
    if not client.command(f"SELECT hasColumnInTable(currentDatabase(), '{EVENTS}', 'backfilled')"):
        # Existing parts store version = deleted. Recompute those values before a
        # backfill can tie a live listen or a replay can tie a deletion.
        client.command(f"""
            ALTER TABLE {EVENTS}
                ADD COLUMN IF NOT EXISTS backfilled UInt8 DEFAULT 0 AFTER deleted,
                MODIFY COLUMN {EVENT_VERSION},
                MATERIALIZE COLUMN version
        """, settings={"mutations_sync": 2})
    elif client.command(f"""
        SELECT count() FROM system.mutations
         WHERE database = currentDatabase() AND table = '{EVENTS}' AND NOT is_done
           AND command LIKE '%MATERIALIZE COLUMN version%'
    """):
        # Another partition worker can see the new column before the rewrite finishes.
        raise RuntimeError(f"Retry after ClickHouse finishes updating {EVENTS} versions")


def _insert(client, rows, columns, **flags):
    # One block per partition: ClickHouse rejects a block spanning more than 100 partitions by default.
    user_id_index = columns.index("user_id")

    def partition(row):
        user_id = row[user_id_index]
        return user_id // USERS_PER_PARTITION

    for _, block in groupby(sorted(rows, key=partition), key=partition):
        client.insert(EVENTS, [(*flags.values(), *row) for row in block], column_names=[*flags, *columns],
                      settings={"async_insert": 0})


def store_listens(client, listens, *, backfilled=False):
    """Store listens, each a payload in PAYLOAD_COLUMNS order.

    A backfilled listen never replaces a live listen of the same instance.
    """
    _insert(client, listens, PAYLOAD_COLUMNS, deleted=0, backfilled=int(backfilled))


def store_deletions(client, instances):
    """Store a delete row for each (user, played, msid, created) instance."""
    _insert(client, instances, INSTANCE_COLUMNS, deleted=1)


def notify_days(client, touched):
    """Keep the day's latest submission and the earliest creation among just the incoming events."""
    client.command(f"""
        INSERT INTO user_listen_ingestions_live
            (epoch, user_id, day, last_created, earliest_created_us, force_recount)
        SELECT {{epoch:UInt64}}, user_id, day, last_created, earliest_created_us, force_recount
          FROM (
              SELECT user_id, day, max(created) AS last_created FROM {EVENTS}
               WHERE (user_id, day) IN (SELECT user_id, day FROM touched)
               GROUP BY user_id, day
          ) AS days INNER JOIN touched USING (user_id, day)
    """, parameters={"epoch": get_import_state(client, STATS_EPOCH)}, external_data=touched,
                   settings={"async_insert": 0})


def notify_history(client, user):
    """Mark all stored days for a recount, even when the user has no surviving listens."""
    client.command(f"""
        INSERT INTO user_listen_ingestions_live (epoch, user_id, day, last_created, force_recount)
        SELECT {{epoch:UInt64}}, user_id, day, max(created), 1 FROM {EVENTS}
         WHERE user_id = {{user:UInt32}} GROUP BY user_id, day
    """, parameters={"user": user, "epoch": get_import_state(client, STATS_EPOCH)}, settings={"async_insert": 0})


def _trim_events(client):
    """Remove each listen deleted before the redelivery window, together with its delete row.

    Such a listen can no longer be redelivered, so its delete row is no longer needed to hide it.
    """
    partitions = client.query("""
        SELECT DISTINCT partition_id FROM system.parts
         WHERE database = currentDatabase() AND table = {table:String} AND active ORDER BY partition_id
    """, parameters={"table": EVENTS}).result_rows
    for (partition,) in partitions:
        # Partition IDs of an integer partition key are the number itself.
        partition = int(partition)
        client.command(f"""
            DELETE FROM {EVENTS} IN PARTITION ID '{partition}' WHERE ({INSTANCE}) IN (
                SELECT {INSTANCE} FROM {EVENTS}
                 WHERE intDiv(user_id, {USERS_PER_PARTITION}) = {partition} AND deleted
                   AND inserted_at < now() - INTERVAL {REDELIVERY_WINDOW} DAY)
        """)


def _trim_epochs(client):
    """Remove day notifications older than every range's last stats epoch.

    An incremental run reads notifications from its range's last stats epoch onwards. A range without
    one, or with an unfinished full refresh, is refreshed in full, which reads no notifications.
    """
    if not client.command("EXISTS TABLE stats_publications"):
        return
    oldest = client.command("SELECT min(epoch) FROM stats_publications FINAL")
    if oldest:
        client.command("DELETE FROM user_listen_ingestions_live WHERE epoch < {oldest:UInt64}",
                       parameters={"oldest": oldest})


def trim(client):
    """Remove what only redeliveries or past stats epochs could need."""
    _trim_events(client)
    _trim_epochs(client)
