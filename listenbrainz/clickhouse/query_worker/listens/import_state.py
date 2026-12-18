"""High-water marks for dump imports and listen ingestion epochs in ClickHouse.

Dump imports keep the id of the last incremental dump in listens: a full dump import
restarts it at the full dump, and the catch-up loads incremental dumps oldest first and
stops at the first failure, so every dump up to the mark is loaded.
"""

from clickhouse_connect.driver import Client

INCREMENTAL_DUMP_STATE = "incremental_dump"
STATS_EPOCH = "stats_epoch"

CREATE_IMPORT_STATE = """
    CREATE TABLE IF NOT EXISTS import_state (
        name LowCardinality(String),
        last_id UInt64,
        version UInt64
    ) ENGINE = ReplacingMergeTree(version)
    ORDER BY name
"""


def get_import_state(ch_client: Client, name: str) -> int:
    """The last id imported for ``name``, 0 if there is none."""
    result = ch_client.query(
        "SELECT last_id FROM import_state FINAL WHERE name = {name:String}",
        parameters={"name": name},
    )
    return result.first_row[0] if result.result_rows else 0


def set_import_state(ch_client: Client, name: str, last_id: int) -> None:
    ch_client.command(
        """
        INSERT INTO import_state (name, last_id, version)
        SELECT {name:String}, {last_id:UInt64}, (SELECT max(version) + 1 FROM import_state)
        """,
        parameters={"name": name, "last_id": last_id},
        settings={"async_insert": 0},
    )


def start_stats_epoch(client: Client) -> int:
    """Return the exclusive upper bound on ingestion epochs covered by this stats run."""
    # Derive both counters from the same snapshot. A concurrent, delayed insert then carries
    # an older row version and cannot reopen an epoch that another report has already closed.
    epoch, version = client.query("""
        SELECT max(last_id) + 1, max(version) + 1 FROM import_state FINAL WHERE name = {name:String}
    """, parameters={"name": STATS_EPOCH}).first_row
    client.insert("import_state", [(STATS_EPOCH, epoch, version)], column_names=["name", "last_id", "version"],
                  settings={"async_insert": 0})
    return epoch
