"""ClickHouse sessions of the stats jobs, which read the live count tables."""
from contextlib import closing, contextmanager
from uuid import uuid4

from listenbrainz.clickhouse.ingestion.stats import CURRENT_VERSION, SCHEMA_VERSION
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import LISTEN_AGGREGATES
from listenbrainz.clickhouse.query_worker.listens.import_state import get_import_state


@contextmanager
def aggregate_client():
    connection = ClickHouseConnection.from_config()
    with closing(connection.connect(session_id=uuid4().hex, settings={"session_timeout": 3600},
                                    send_receive_timeout=7200, form_encode_query_params=True)) as client:
        if not client.command("EXISTS TABLE import_state") or get_import_state(client, SCHEMA_VERSION) < CURRENT_VERSION:
            # Only the maintenance job installs the live tables, so it never races another installer.
            raise RuntimeError("Live stats tables are not installed yet. "
                               "Run `manage.py clickhouse maintain_live_stats` first.")
        # Pin every table reference, including the publication fingerprint, for this stats session.
        client.command("SET " + ", ".join(f"param_{table.name} = '{table.name}_live'" for table in LISTEN_AGGREGATES))
        yield client


@contextmanager
def temporary_table(client, name, definition, parameters=None):
    client.command(f"CREATE TEMPORARY TABLE {name} {definition}", parameters=parameters)
    try:
        yield
    finally:
        client.command(f"DROP TEMPORARY TABLE {name} SETTINGS max_table_size_to_drop = 0")


@contextmanager
def bulk_stats_client():
    """Allow whole-population aggregates and sorts to spill to disk."""
    with aggregate_client() as client:
        client.command("""
            SET optimize_aggregation_in_order = 1, join_algorithm = 'auto',
                max_bytes_before_external_group_by = 4294967296, max_bytes_before_external_sort = 4294967296
        """)
        yield client


DAYS = "day >= {start:Date} AND day < {end:Date}"


@contextmanager
def recording_plays(client, params, fields, *, unit="0", per_user=True):
    """Sum daily recording counts before looking up the labels each report needs.

    A recording ID determines the submitted fields. ANY avoids multiplying
    counts when several copies of a label have yet to merge.
    """
    user = "user_id, " if per_user else ""
    plays = f"""
        SELECT {user}unit, plays, {fields}
          FROM (
              SELECT {user}{unit} AS unit, recording_id, sum(listen_count) AS plays
                FROM {{user_recording_stats_daily:Identifier}} WHERE {DAYS}
               GROUP BY {user}unit, recording_id
          ) AS counts
          ANY LEFT JOIN (
              SELECT recording_id, {fields}, true AS matched FROM {{recording_metadata:Identifier}}
          ) AS labels USING (recording_id)
         WHERE NOT throwIf(matched = 0, 'Missing metadata for a counted recording')
    """
    if per_user:
        definition = f"ENGINE = MergeTree ORDER BY user_id AS {plays} SETTINGS join_algorithm = 'full_sorting_merge'"
        with temporary_table(client, "recording_plays", definition, params):
            yield "recording_plays"
    else:
        yield f"({plays})"
