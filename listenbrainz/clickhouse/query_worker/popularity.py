"""Update and publish one popularity table at a time, then checkpoint the complete run."""
import logging
from contextlib import closing
from uuid import uuid4

from more_itertools import chunked

from listenbrainz.clickhouse import popularity_messages as messages
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.listens.import_state import start_stats_epoch
from listenbrainz.clickhouse.query_worker.popularity_queries import popularity_snapshot, update_popularity
from listenbrainz.clickhouse.query_worker.popularity_queries.schema import popularity_schema_ready


logger = logging.getLogger(__name__)
# Even a per-artist row contains just two MBIDs and two counts.
BATCH_SIZE = 5000


def _previous_publication(client):
    """Only a run with a creation cutoff can be extended."""
    rows = client.query("""
        SELECT epoch, max_created_us FROM stats_publications FINAL
         WHERE stat = 'popularity' AND stats_range = 'all_time' AND max_created_us IS NOT NULL
    """).result_rows
    return rows[0] if rows else None


def _messages(client, epoch, incremental):
    """Only full loads need start and end messages to stage and swap tables."""
    if not incremental:
        yield {"type": messages.START}

    with closing(update_popularity(client, epoch, incremental)) as queries:
        for name, query in queries:
            columns = messages.COLUMNS[name]
            count = 0
            with client.query_rows_stream(query, query_formats={"UUID": "string"}) as rows:
                records = (dict(zip(columns, row, strict=True)) for row in rows)
                for data in chunked(records, BATCH_SIZE):
                    yield {"type": messages.BATCH, "table": name, "data": data, "incremental": incremental}
                    count += len(data)
            logger.info("Queued %d rows for popularity.%s", count, name)

    if not incremental:
        yield {"type": messages.END}


def _save_progress(client, epoch, max_created_us=None):
    client.command("""
        INSERT INTO stats_publications (stat, stats_range, epoch, max_created_us, published)
        VALUES ('popularity', 'all_time', {epoch:UInt64}, {max_created_us:Nullable(Int64)}, {published:Bool})
    """, parameters={"epoch": epoch, "max_created_us": max_created_us,
                     "published": max_created_us is not None}, settings={"async_insert": 0})


def _refresh(client, incremental):
    if not popularity_schema_ready(client):
        raise RuntimeError("Run `manage.py clickhouse init_schema` before popularity.")
    live_stats = client.command("EXISTS TABLE user_listen_ingestions_live") and client.command(
        "EXISTS TABLE import_state"
    )
    if incremental and not live_stats:
        raise RuntimeError("Run `manage.py clickhouse maintain_live_stats` before incremental popularity.")
    epoch = start_stats_epoch(client) if live_stats else 0
    previous = _previous_publication(client) if incremental else None
    previous_epoch, previous_max_created_us = previous or (None, None)
    if incremental and previous_epoch is None:
        logger.info("No popularity checkpoint, rebuilding all users")
    incremental = previous_epoch is not None
    with popularity_snapshot(client, previous_epoch, epoch, previous_max_created_us) as max_created_us:
        if live_stats:
            # Clear the cutoff before changing any contributions so an interrupted
            # run forces a full rebuild, even if it never publishes a batch.
            _save_progress(client, epoch)
        yield from _messages(client, epoch, incremental)
        if live_stats:
            # The publisher resumes this generator only after RabbitMQ confirms each message.
            _save_progress(client, epoch, max_created_us)
    logger.info("Queued ListenBrainz popularity at epoch %d", epoch)


def popularity(incremental=False):
    """Refresh global and per-artist popularity from the same surviving listens."""
    connection = ClickHouseConnection.from_config()
    settings = {
        "session_timeout": 3600,
        "join_algorithm": "auto",
        "max_bytes_before_external_group_by": 4 * 1024**3,
        "max_bytes_before_external_sort": 4 * 1024**3,
    }
    with closing(connection.connect(session_id=uuid4().hex, settings=settings, send_receive_timeout=7200)) as client:
        yield from _refresh(client, incremental)
