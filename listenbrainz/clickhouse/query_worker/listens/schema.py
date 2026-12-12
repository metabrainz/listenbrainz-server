"""ClickHouse schema of the listens and their import state."""

from clickhouse_connect.driver import Client

from listenbrainz.clickhouse.query_worker.listens.aggregates import ensure_aggregates

# Where the listen was played (see LISTEN_SOURCE_FIELDS in dump_listenstore). Dumps written
# before the column existed omit it, so their listens keep the default.
LISTEN_SOURCE_COLUMN = "listen_source LowCardinality(String) DEFAULT ''"

# Columns added after listens was first created, which ensure_schema adds to an existing table.
ADDED_LISTEN_COLUMNS = (LISTEN_SOURCE_COLUMN,)

# The columns of a listen, as in the Spark listen dumps (SPARK_LISTENS_SCHEMA).
LISTEN_COLUMNS = f"""
        listened_at DateTime64(3),
        created DateTime64(3) DEFAULT now64(3),
        user_id UInt32,
        recording_msid UUID,
        artist_name String,
        artist_credit_id Nullable(Int64),
        release_name Nullable(String),
        release_mbid Nullable(UUID),
        recording_name String,
        recording_mbid Nullable(UUID),
        artist_credit_mbids Array(UUID),
        {LISTEN_SOURCE_COLUMN}
"""

LISTEN_COLUMN_NAMES = [
    "listened_at", "created", "user_id", "recording_msid", "artist_name", "artist_credit_id",
    "release_name", "release_mbid", "recording_name", "recording_mbid", "artist_credit_mbids",
    "listen_source",
]

# One row per listen; (user_id, listened_at, recording_msid) identifies it in LB.
CREATE_LISTENS_TABLE = f"""
    CREATE TABLE {{if_not_exists}} {{name}} (
        {LISTEN_COLUMNS}
    ) ENGINE = MergeTree()
    ORDER BY (user_id, listened_at, recording_msid)
"""

CREATE_TABLES = [
    CREATE_LISTENS_TABLE.format(if_not_exists="IF NOT EXISTS", name="listens"),
    """
    CREATE TABLE IF NOT EXISTS deleted_listens (
        user_id UInt32, listened_at DateTime64(3), recording_msid UUID, created DateTime64(3)
    ) ENGINE = ReplacingMergeTree ORDER BY (user_id, listened_at, recording_msid, created)
    """,
    """
    CREATE TABLE IF NOT EXISTS deleted_user_history (
        user_id UInt32, max_created DateTime64(6)
    ) ENGINE = ReplacingMergeTree(max_created) ORDER BY user_id
    """,
    # High-water marks of incremental imports (see import_state.py).
    """
    CREATE TABLE IF NOT EXISTS import_state (
        name LowCardinality(String),
        last_id UInt64,
        version UInt64
    ) ENGINE = ReplacingMergeTree(version)
    ORDER BY name
    """,
]


def create_listens_table(ch_client: Client, name: str) -> None:
    """Create an empty table with the schema of listens (not that of an existing listens)."""
    ch_client.command(CREATE_LISTENS_TABLE.format(if_not_exists="", name=name))


def ensure_schema(ch_client: Client, *, full_replacement: bool = False) -> None:
    """Create the schema; idempotent, so safe to call from every job."""
    for statement in CREATE_TABLES:
        ch_client.command(statement)
    # The aggregates read these columns, so add them before ensure_aggregates rebuilds the stream.
    for column in ADDED_LISTEN_COLUMNS:
        ch_client.command(f"ALTER TABLE listens ADD COLUMN IF NOT EXISTS {column}")
    if not full_replacement:
        ensure_aggregates(ch_client)
