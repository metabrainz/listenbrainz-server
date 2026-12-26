"""Copy the listens stored before live capture began from PostgreSQL into ClickHouse.

Each listen partition is read in index order, a page at a time, with the mapping of the spark
dumps. After storing a page, the scan appends a checkpoint, so an interrupted run resumes after the
last stored page. A page stored twice is kept once, and a listen also delivered live keeps its live row.
"""
import logging
import re
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from sqlalchemy import create_engine, text

from listenbrainz.clickhouse.ingestion.changes import store_listens
from listenbrainz.clickhouse.ingestion.listen_source import listen_source_sql
from listenbrainz.clickhouse.ingestion.storage import ensure_ingestion_schema
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.db.listens import ListenKey, partition_page_query


class Checkpoint(NamedTuple):
    user_id: int = 0
    listened_at_us: int = 0
    recording_msid: str = ""
    rows_read: int = 0
    complete: int = 0

    def status(self, partition):
        return partition, self.rows_read, bool(self.complete)


logger = logging.getLogger(__name__)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
CHECKPOINTS = "listen_backfill_progress"
NOT_STARTED = Checkpoint()

CREATE_PROGRESS = f"""
    CREATE TABLE IF NOT EXISTS {CHECKPOINTS} (
        boundary String, partition_name String,
        user_id UInt32, listened_at_us Int64, recording_msid String, rows_read UInt64, complete UInt8
    ) ENGINE = MergeTree ORDER BY (boundary, partition_name)
"""
PAGE_COLUMNS = "l.listened_at, l.created, l.user_id, l.recording_msid, l.data"
# The forms of UUID text that PostgreSQL's uuid cast accepts: optionally in braces, with an optional hyphen
# after each group of four digits. Other text is not cast, so a malformed MBID can not fail a page.
_HEX = "[0-9a-f]{4}(-?[0-9a-f]{4}){7}"
UUID_TEXT = f"^({_HEX}|[{{]{_HEX}[}}])$"


def _mbid(value):
    """SQL for the canonical text of the MBID in ``value``, or NULL if it is malformed."""
    return f"CASE WHEN {value} ~* '{UUID_TEXT}' THEN CAST({value} AS UUID)::TEXT END"


def _submitted_mbids(value):
    """SQL for the canonical text of the well-formed MBIDs in the JSON array ``value``, in order."""
    return f"""ARRAY(SELECT CAST(mbid AS UUID)::TEXT
                       FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof({value}) = 'array' THEN {value} END)
                            WITH ORDINALITY AS submitted(mbid, position)
                      WHERE mbid ~* '{UUID_TEXT}' ORDER BY position)"""


def mapped_page_query(page_query):
    """The page's listens in storage's column order (changes.PAYLOAD_COLUMNS), with the spark dump's mapping.

    Like the spark dump, a listen takes all its metadata from its mapping or all of it from its submission,
    never a mixture. Unlike the spark dump, keep created to the microsecond, because it identifies the listen.
    """
    def pick(submitted, mapped):
        return f"CASE WHEN m.artist_credit_id IS NULL THEN {submitted} ELSE {mapped} END"
    return f"""
      WITH page AS ({page_query})
    SELECT p.user_id
         , (extract(epoch FROM p.listened_at) * 1000000)::BIGINT AS listened_at_us
         , p.recording_msid::TEXT AS recording_msid
         , (extract(epoch FROM p.created) * 1000000)::BIGINT AS created_us
         , {pick("p.data->>'artist_name'", "mbc.artist_data->>'name'")} AS artist_name
         , m.artist_credit_id
         , {pick("p.data->>'release_name'", "mbc.release_data->>'name'")} AS release_name
         , {pick(_mbid("p.data->'additional_info'->>'release_mbid'"), "mbc.release_mbid::TEXT")} AS release_mbid
         , {pick("p.data->>'track_name'", "mbc.recording_data->>'name'")} AS recording_name
         , {pick(_mbid("p.data->'additional_info'->>'recording_mbid'"), "mbc.recording_mbid::TEXT")}
               AS recording_mbid
         , {pick(_submitted_mbids("p.data->'additional_info'->'artist_mbids'"), "mbc.artist_mbids::TEXT[]")}
               AS artist_credit_mbids
         , {listen_source_sql("p.data")} AS listen_source
      FROM page p
 -- prefer the user's own mapping, then the mbid mapper's mapping, finally other users' mappings
 LEFT JOIN mapping.mbid_manual_mapping user_mm
        ON user_mm.recording_msid = p.recording_msid AND user_mm.user_id = p.user_id
 LEFT JOIN mapping.mbid_mapping mm
        ON mm.recording_msid = p.recording_msid
 LEFT JOIN mapping.mbid_manual_mapping_top other_mm
        ON other_mm.recording_msid = p.recording_msid
 LEFT JOIN mapping.mb_metadata_cache mbc
        ON mbc.recording_mbid = COALESCE(user_mm.recording_mbid, mm.recording_mbid, other_mm.recording_mbid)
     CROSS JOIN LATERAL (SELECT (mbc.artist_data->'artist_credit_id')::INT AS artist_credit_id) m
  ORDER BY p.user_id, p.listened_at DESC, p.recording_msid
"""


def check_boundary(conn, boundary):
    """Fail unless the source holds every listen written before the boundary.

    A load-balanced read endpoint can give each connection a different replica, so check every page.
    """
    if not conn.execute(text("""
        SELECT CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn()
                    ELSE pg_current_wal_lsn() END >= CAST(:boundary AS pg_lsn)
    """), {"boundary": boundary}).scalar_one():
        raise ValueError("The backfill database has not reached the capture WAL position")


def source_partitions(engine, boundary):
    """The names of the listen partitions, quoted where needed."""
    with engine.connect() as conn:
        check_boundary(conn, boundary)
        partitions = conn.execute(text("""
            SELECT inhrelid::regclass::TEXT AS partition FROM pg_inherits
             WHERE inhparent = 'public.listen'::regclass ORDER BY partition
        """)).scalars().all()
    if not partitions:
        raise ValueError("No listen partitions in the source database")
    return partitions


def progress(client, boundary, partition) -> Checkpoint:
    """The partition's last checkpoint: resume key, rows read and whether it is complete."""
    result = client.query(f"""
        SELECT user_id, listened_at_us, recording_msid, rows_read, complete FROM {CHECKPOINTS}
         WHERE boundary = {{boundary:String}} AND partition_name = {{partition:String}}
         ORDER BY rows_read DESC, complete DESC LIMIT 1
    """, parameters={"boundary": boundary, "partition": partition}).result_rows
    return Checkpoint(*result[0]) if result else NOT_STARTED


def read_page(engine, partition, boundary, after: Checkpoint, page_size):
    """Read the listens following ``after`` in the partition's index order, as rows to store."""
    after_key = None
    if after.recording_msid:
        listened_at = EPOCH + timedelta(microseconds=after.listened_at_us)
        after_key = ListenKey(after.user_id, listened_at, after.recording_msid)
    query, args = partition_page_query(partition, PAGE_COLUMNS, "TRUE", after_key)
    with engine.begin() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        conn.exec_driver_sql("SET LOCAL statement_timeout = '120s'")
        check_boundary(conn, boundary)
        return conn.execute(text(mapped_page_query(query)), {**args, "page_size": page_size}).all()


def scan_partition(engine, client, boundary, partition, *, page_size, max_pages, rows_per_second):
    state = progress(client, boundary, partition)
    pages = 0
    while not state.complete and (max_pages is None or pages < max_pages):
        started = time.monotonic()
        listens = read_page(engine, partition, boundary, state, page_size)
        if listens:
            # The rows come from typed columns, so unlike deliveries they need no validation.
            store_listens(client, listens, backfilled=True)
            last = listens[-1]
            state = Checkpoint(last.user_id, last.listened_at_us, last.recording_msid, state.rows_read + len(listens))
        else:
            state = state._replace(complete=1)
        client.insert(CHECKPOINTS, [(boundary, partition, *state)], settings={"async_insert": 0})
        pages += 1
        if rows_per_second and listens:
            time.sleep(max(0, len(listens) / rows_per_second - (time.monotonic() - started)))
    logger.info("Backfill partition %s: %d rows, complete=%s", partition, state.rows_read, bool(state.complete))
    return state.status(partition)


def run_backfill(config, boundary, partitions=(), *, page_size=20_000, max_pages=None, rows_per_second=None,
                 status=False):
    """Scan the given partitions, or all of them, one after another and report each one's progress."""
    if not re.fullmatch(r"[0-9a-fA-F]{1,8}/[0-9a-fA-F]{1,8}", boundary):
        raise ValueError("Expected a PostgreSQL WAL position such as 0/16B6C50")
    # Spell the boundary one way, so a resumed run finds the checkpoints of the run before it.
    boundary = "/".join(f"{int(part, 16):X}" for part in boundary.split("/"))
    engine = create_engine(config.get("CLICKHOUSE_BACKFILL_DATABASE_URI") or config["SQLALCHEMY_LISTENS_URI"])
    try:
        existing = source_partitions(engine, boundary)
        unknown = set(partitions) - set(existing)
        if unknown:
            raise ValueError(f"Unknown listen partitions: {sorted(unknown)}")
        names = sorted(set(partitions) or existing)
        with closing(ClickHouseConnection.from_config().connect()) as client:
            if status:
                if not client.command(f"EXISTS TABLE {CHECKPOINTS}"):
                    return [NOT_STARTED.status(name) for name in names]
                return [progress(client, boundary, name).status(name) for name in names]
            ensure_ingestion_schema(client)
            client.command(CREATE_PROGRESS)
            return [scan_partition(engine, client, boundary, name, page_size=page_size, max_pages=max_pages,
                                   rows_per_second=rows_per_second)
                    for name in names]
    finally:
        engine.dispose()
