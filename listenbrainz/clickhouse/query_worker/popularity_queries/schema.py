"""Persistent ClickHouse tables for the popularity baseline."""

from listenbrainz.clickhouse.ingestion.changes import PARTITION
from listenbrainz.clickhouse.query_worker.popularity_queries.contributions import COUNT_QUERIES


# Column order and sorting keys must match the temporary tables used by REPLACE PARTITION.
MAPPINGS = {
    "artist_keys": ("artist_mbid UUID, artist_id Int32", "artist_id"),
    "recording_keys": ("recording_mbid UUID, recording_id Int32", "recording_id"),
    "group_membership": ("release_mbid UUID, release_group_id Int32, release_group_mbid Nullable(UUID)", "release_mbid"),
}


def _contribution_table(fields):
    columns = ", ".join(f"{field}_id Int32" for field in fields)
    keys = ", ".join(f"{field}_id" for field in fields)
    return f"""
        (user_id UInt32, {columns}, listen_count Int64, version UInt64, deleted UInt8)
        ENGINE = ReplacingMergeTree(version, deleted) {PARTITION} ORDER BY (user_id, {keys})
    """


TABLES = {
    f"popularity_saved_{name}": f"({columns}) ENGINE = MergeTree ORDER BY {key}"
    for name, (columns, key) in MAPPINGS.items()
} | {
    "popularity_user_" + "_".join(fields): _contribution_table(fields) for fields in COUNT_QUERIES
}


def popularity_schema_ready(client):
    count = client.command("""
        SELECT count() FROM system.tables
         WHERE database = currentDatabase() AND name IN {names:Array(String)}
    """, parameters={"names": list(TABLES)})
    return count == len(TABLES)


def ensure_popularity_schema(client):
    """Create missing tables without letting an old checkpoint extend an empty baseline."""
    if popularity_schema_ready(client):
        return
    # Invalidate before creation so even an interrupted repair requires a full refresh.
    client.command("""
        DELETE FROM stats_publications WHERE stat = 'popularity' AND stats_range = 'all_time'
        SETTINGS lightweight_deletes_sync = 1
    """)
    for table, definition in TABLES.items():
        client.command(f"CREATE TABLE IF NOT EXISTS {table} {definition}")
