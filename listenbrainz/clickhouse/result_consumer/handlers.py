import re
from functools import wraps

import requests
from flask import current_app
from requests import HTTPError

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.db import couchdb, stats


def handle_dump_imported(message):
    """Handle the success or failure of a dump import."""
    dump_type = message.get("dump_type", "unknown")
    dump_id = message.get("dump_id")
    status = message.get("status", "unknown")
    total_inserted = message.get("total_inserted", 0)
    added = message.get("added", 0)
    pending = message.get("pending")
    error = message.get("error")

    remaining = f", {pending} dump(s) still pending" if pending else ""

    if status == "success":
        current_app.logger.info(
            f"ClickHouse dump import complete: type={dump_type}, id={dump_id}, "
            f"listens in dump={total_inserted}, new listens={added}{remaining}"
        )
    else:
        current_app.logger.error(
            f"ClickHouse dump import failed: type={dump_type}, id={dump_id}, error={error}{remaining}"
        )


def handle_schema_initialized(message):
    """Handle the success or failure of ClickHouse schema initialization."""
    status = message.get("status", "unknown")
    if status == "success":
        current_app.logger.info("ClickHouse schema initialized")
    else:
        current_app.logger.error("ClickHouse schema initialization failed: %s", message.get("error"))


class RetryClickHouseResult(RuntimeError):
    """Ask the consumer to requeue this delivery."""


def _handle_couchdb_errors(handler):
    @wraps(handler)
    def wrapped(message):
        try:
            return handler(message)
        except (couchdb.RetryableDocumentError, requests.ConnectionError, requests.Timeout,
                requests.exceptions.ChunkedEncodingError) as exc:
            raise RetryClickHouseResult(f"Retrying {message['type']} after a CouchDB failure") from exc
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in (408, 429) or (status is not None and status >= 500):
                raise RetryClickHouseResult(f"Retrying {message['type']} after CouchDB returned {status}") from exc
            current_app.logger.exception("Permanent HTTP failure in ClickHouse handler for '%s'", message["type"])

    return wrapped


def _stats_database(stat, message):
    if (message["stats_range"] not in ALLOWED_STATISTICS_RANGE
            or not re.fullmatch(r"[0-9]{20}-[0-9]{20}(?:-v2)?", message["run_id"])):
        raise ValueError(f"Invalid {stat} stats range or run ID")
    return f"clickhouse_{stat}_{message['stats_range']}_{message['run_id']}"


def _stats_prefix(database):
    return database.rsplit("_", 1)[0] + "_"


def _has_completed_successor(database):
    completed = couchdb.latest_completed_stats_database(_stats_prefix(database))
    return completed is not None and completed > database


def _is_current_database(database):
    latest = couchdb.latest_database(_stats_prefix(database))
    if latest is None or latest < database:
        raise RetryClickHouseResult(f"Waiting for the bulk start for {database}")
    return latest == database


@_handle_couchdb_errors
def handle_stats_start(message):
    stat = message["type"].removeprefix("clk_").removesuffix("_start")
    database = _stats_database(stat, message)
    if database.endswith(couchdb.STATS_GENERATION_SUFFIX) and _has_completed_successor(database):
        return
    try:
        couchdb.create_database(database)
    except HTTPError as exc:
        if exc.response.status_code != 412:  # Replay of a start message.
            raise


@_handle_couchdb_errors
def handle_stats(message):
    stat = message["type"].removeprefix("clk_")
    database = _stats_database(stat, message)
    versioned = database.endswith(couchdb.STATS_GENERATION_SUFFIX)
    incremental = message.get("incremental", False)
    if versioned:
        if _has_completed_successor(database):
            return
        if incremental and couchdb.fetch_exact_data(database, couchdb.STATS_COMPLETE_DOCUMENT) is None:
            raise RetryClickHouseResult(f"Waiting for completion of {database}")
    elif incremental and not _is_current_database(database):
        return
    epoch = message["epoch"]
    data = [{**doc, "stats_epoch": epoch} for doc in message["data"]]
    try:
        stats.insert(database, message["from_ts"], message["to_ts"], data)
        if versioned and not incremental:
            couchdb.write_stats_batch_receipt(database, message["batch_index"])
    except HTTPError as exc:
        if exc.response.status_code != 404:
            raise
        # A requeued start can arrive after its data. Drop the batch only if its generation was retired.
        if versioned or _is_current_database(database):
            raise RetryClickHouseResult(f"Retrying write to {database}") from exc


@_handle_couchdb_errors
def handle_stats_end(message):
    stat = message["type"].removeprefix("clk_").removesuffix("_end")
    database = _stats_database(stat, message)
    if database.endswith(couchdb.STATS_GENERATION_SUFFIX):
        if _has_completed_successor(database):
            return
        if not couchdb.complete_stats_publication(database, message["batch_count"]):
            raise RetryClickHouseResult(f"Waiting for publication batches for {database}")
    elif not _is_current_database(database):
        return
    couchdb.delete_database(_stats_prefix(database), older_than=database)


RESPONSE_HANDLERS = {
    "clk_dump_import": handle_dump_imported,
    "clk_schema_initialization": handle_schema_initialized,
}
for _stat in stats.CLICKHOUSE_USER_STATS:
    RESPONSE_HANDLERS[f"clk_{_stat}_start"] = handle_stats_start
    RESPONSE_HANDLERS[f"clk_{_stat}"] = handle_stats
    RESPONSE_HANDLERS[f"clk_{_stat}_end"] = handle_stats_end


def get_handler(message_type: str):
    """Get the handler function for a message type."""
    return RESPONSE_HANDLERS.get(message_type)
