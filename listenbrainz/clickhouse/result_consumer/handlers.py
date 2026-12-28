import re
from functools import wraps

import requests
from flask import current_app
from requests import HTTPError

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import listener_messages, popularity_messages, sitewide_messages, yim_messages
from listenbrainz.clickhouse.result_consumer import popularity, year_in_music
from listenbrainz.db import couchdb, stats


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
            or not re.fullmatch(r"[0-9]{20}-[0-9]{20}", message["run_id"])):
        raise ValueError(f"Invalid {stat} stats range or run ID")
    return f"clickhouse_{stat}_{message['stats_range']}_{message['run_id']}"


def _is_current_database(database):
    latest = couchdb.latest_database(database.rsplit("_", 1)[0] + "_")
    if latest is None or latest < database:
        raise RetryClickHouseResult(f"Waiting for the bulk start for {database}")
    return latest == database


@_handle_couchdb_errors
def handle_stats_start(message):
    stat = message["type"].removeprefix("clk_").removesuffix("_start")
    database = _stats_database(stat, message)
    try:
        couchdb.create_database(database)
    except HTTPError as exc:
        if exc.response.status_code != 412:  # Replay of a start message.
            raise


@_handle_couchdb_errors
def handle_stats(message):
    stat = message["type"].removeprefix("clk_")
    database = _stats_database(stat, message)
    if message.get("incremental") and not _is_current_database(database):
        return
    epoch = message["epoch"]
    data = [{**doc, "stats_epoch": epoch} for doc in message["data"]]
    try:
        stats.insert(database, message["from_ts"], message["to_ts"], data,
                     key=listener_messages.KEYS.get(stat, "user_id"))
    except HTTPError as exc:
        if exc.response.status_code != 404:
            raise
        # A requeued start can arrive after its data. Drop the batch only if its generation was retired.
        if _is_current_database(database):
            raise RetryClickHouseResult(f"Retrying write to {database}") from exc


@_handle_couchdb_errors
def handle_stats_end(message):
    stat = message["type"].removeprefix("clk_").removesuffix("_end")
    database = _stats_database(stat, message)
    if not _is_current_database(database):
        return
    prefix = database.rsplit("_", 1)[0] + "_"
    couchdb.delete_database(prefix, older_than=database)


@_handle_couchdb_errors
def handle_sitewide_stats(message):
    stat, stats_range = message["stat"], message["stats_range"]
    if stat not in sitewide_messages.STATS or stats_range not in ALLOWED_STATISTICS_RANGE:
        raise ValueError("Invalid sitewide stat or range")
    report = {"data": message["data"], "stats_epoch": message["epoch"]}
    if stat in sitewide_messages.ENTITIES:
        report["count"] = message["count"]
    # Keep manual comparisons separate from the documents served by the sitewide API.
    stats.insert_sitewide_stats(f"clickhouse_{stat}", stats_range, message["from_ts"], message["to_ts"], report)


RESPONSE_HANDLERS = {
    "clk_schema_initialization": handle_schema_initialized,
    sitewide_messages.RESULT: handle_sitewide_stats,
    yim_messages.START: year_in_music.handle_start,
    yim_messages.BATCH: year_in_music.handle_batch,
    yim_messages.END: year_in_music.handle_end,
    popularity_messages.START: popularity.handle_start,
    popularity_messages.BATCH: popularity.handle_batch,
    popularity_messages.END: popularity.handle_end,
}
for _stat in stats.CLICKHOUSE_USER_STATS | listener_messages.KEYS.keys():
    RESPONSE_HANDLERS[f"clk_{_stat}_start"] = handle_stats_start
    RESPONSE_HANDLERS[f"clk_{_stat}"] = handle_stats
    RESPONSE_HANDLERS[f"clk_{_stat}_end"] = handle_stats_end


def get_handler(message_type: str):
    """Get the handler function for a message type."""
    return RESPONSE_HANDLERS.get(message_type)
