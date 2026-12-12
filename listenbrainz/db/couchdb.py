import json
import re
from itertools import cycle
from time import monotonic, sleep
from typing import BinaryIO
from urllib.parse import quote

import requests
import orjson
from requests.exceptions import ChunkedEncodingError
from sentry_sdk import start_span

from urllib3 import Retry
from urllib3.exceptions import InvalidHeader, MaxRetryError, NewConnectionError

# stat type followed by a underscore followed by a date in YYYYMMDD format
DATABASE_NAME_PATTERN = re.compile(r"([a-zA-Z]+)_(\w+)_(\d{8})")

DATABASE_LOCK_FILE = "LOCK"
STATS_GENERATION_SUFFIX = "-v2"
STATS_COMPLETE_DOCUMENT = "publication-complete"
STATS_BATCH_PREFIX = "publication-batch-"

# _request decides replay safety, including for CouchDB's read-only POSTs.
_READ_RETRY = Retry(total=0, allowed_methods=None, status_forcelist=(429, 500, 502, 503, 504),
                    respect_retry_after_header=False)
_DUMP_RETRY = _READ_RETRY.new(total=3, respect_retry_after_header=True)


class _NodePool:
    def __init__(self, hosts):
        urls = []
        for host, port in hosts:
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            urls.append(f"http://{host}:{port}")
        self.urls = tuple(dict.fromkeys(urls))
        self.starts = cycle(range(len(self.urls)))

    def ordered(self):
        if not self.urls:
            raise requests.ConnectionError("No CouchDB hosts are configured")
        # Snapshot the order so concurrent requests can rotate independently.
        start = next(self.starts)
        return self.urls[start:] + self.urls[:start]


_nodes = _NodePool(())
_auth = None
_database_prefix = ""


def init(user, password, hosts, database_prefix):
    """Configure the CouchDB cluster connection.

    Args:
        user: CouchDB admin user name
        password: CouchDB admin password
        hosts: (host, port) pairs for coordinators in the same writable cluster
        database_prefix: prefix to apply to all application CouchDB database names
    """
    global _auth, _nodes, _database_prefix
    _auth = (user, password)
    _nodes = _NodePool(hosts)
    _database_prefix = database_prefix


def get_base_url():
    """Return a single authenticated URL for callers that manage their own HTTP requests."""
    user, password = _auth
    address = _nodes.ordered()[0].removeprefix("http://")
    return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{address}"


def _request(method, path, *, session=requests, replayable=False, retry=_READ_RETRY, **kwargs):
    """Send an authenticated request to a cluster-relative path and return the response.

    Rotate the starting coordinator once per call. On transient failures, try each
    node once. A larger retry budget lets dumps cycle through small clusters again.

    GET, HEAD and read-only POSTs marked replayable=True can be repeated after a
    lost reply. Writes can move to another node only if the connection was never
    established. Callers handle the final HTTP status, including 404 for a missing
    document. Transport errors propagate when retries are exhausted or unsafe.
    """
    nodes = _nodes.ordered()
    replayable = replayable or method in ("GET", "HEAD")
    attempt_limit = max(len(nodes), 1 + retry.total)
    retry_at = {}
    for attempt in range(attempt_limit):
        # Wrap around this call's node order without advancing the shared rotation.
        endpoint = nodes[attempt % len(nodes)]
        if endpoint in retry_at:
            sleep(max(0, retry_at.pop(endpoint) - monotonic()))
        last = attempt + 1 == attempt_limit
        try:
            response = session.request(method, endpoint + path, auth=_auth, timeout=(2, 60), **kwargs)
        except (requests.ConnectionError, requests.Timeout, ChunkedEncodingError) as exc:
            if last or not (replayable or _connection_not_established(exc)):
                raise
            continue
        retry_after = response.headers.get("Retry-After") if retry.respect_retry_after_header else None
        if last or not replayable or not retry.is_retry(method, response.status_code, bool(retry_after)):
            return response
        response.close()
        # A busy node's Retry-After applies when we revisit it. Try its peers immediately.
        if retry_after:
            try:
                retry_at[endpoint] = monotonic() + retry.parse_retry_after(retry_after)
            except InvalidHeader:
                pass  # A malformed delay should still allow failover.


def _connection_not_established(exc):
    # A refused connection is safe to retry even for a write. A lost reply can
    # mean CouchDB already applied the mutation.
    cause = exc.args[0] if exc.args else None
    return isinstance(exc, requests.ConnectTimeout) or (
        isinstance(cause, MaxRetryError) and isinstance(cause.reason, NewConnectionError)
    )


def _add_database_prefix(database: str):
    return f"{_database_prefix}{database}"


def _remove_database_prefix(database: str):
    if _database_prefix and database.startswith(_database_prefix):
        return database[len(_database_prefix):]
    return database


def _database_path(database: str):
    return f"/{_add_database_prefix(database)}"


def _get_database_url(database: str):
    return get_base_url() + _database_path(database)


def create_database(database: str):
    """ Create a couchdb database with the given name.

    For example, if prefix is artists_weekly and the day is 2022-07-10 then the newly
    created couchdb database will be named artists_weekly_20220710.

    Args:
         database: the database's name
    """
    response = _request("PUT", _database_path(database))
    response.raise_for_status()


def list_databases(stat_prefix: str, *, limit: int | None = None) -> list[str]:
    """Return matching database names in descending order, newest generation first."""
    prefix = _add_database_prefix(stat_prefix)
    params = {
        "descending": "true",
        # Database names are ASCII. This upper bound includes every suffix of the prefix.
        "startkey": json.dumps(prefix + "\ufff0"),
        "endkey": json.dumps(prefix),
    }
    if limit is not None:
        params["limit"] = limit
    response = _request("GET", "/_all_dbs", params=params)
    response.raise_for_status()
    return [_remove_database_prefix(database) for database in response.json()]


def latest_database(stat_prefix: str) -> str | None:
    databases = list_databases(stat_prefix, limit=1)
    return databases[0] if databases else None


def delete_database(prefix: str, *, older_than: str | None = None):
    """ Delete all but the latest database whose name starts with the given prefix.

    Before deleting, the existence of a LOCK file is checked. If a file named LOCK,
    exists in the database then it is not deleted.

    Args:
         prefix: the string to match database names with
         older_than: the replacement database to keep along with any newer ones

    Returns:
        tuple of name of databases that were deleted and which matched the prefix
        but weren't deleted
    """
    databases = list_databases(prefix)
    # remove the latest database from the list then delete the databases remaining in the list.
    if older_than is None:
        databases = databases[1:]
    else:
        if older_than not in databases:
            return [], []  # The replacement has not been created, or it has already been retired.
        databases = databases[databases.index(older_than) + 1:]

    deleted, retained = [], []

    for database in databases:
        if check_database_lock(database):
            retained.append(database)
        else:
            response = _request("DELETE", _database_path(database))
            response.raise_for_status()
            deleted.append(database)

    return deleted, retained


def fetch_data(prefix: str, user_id: int):
    """ Retrieve data from couchdb for given stat type and user.

    For each stat type, a database is created daily. We do not have a way to do this atomically so the latest
    database for a type may be incomplete when we query it. So, query all databases for given stat 1 by 1 in
    descending order of their creation until user data is found.

    Args:
         prefix: the string to match database names with
         user_id: the user to retrieve data for
    """
    databases = list_databases(prefix)

    for database in databases:
        document = fetch_exact_data(database, str(user_id))
        if document is not None:
            return document

    return None


def fetch_exact_data(database: str, document_id: str):
    """ Retrieve data from couchdb for the exact given database and document id.
    Args:
         database: the database name to retrieve data from
         document_id: the document_id to retrieve data for
    """
    response = _request("GET", f"{_database_path(database)}/{document_id}")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def latest_completed_stats_database(prefix: str) -> str | None:
    """Find the newest readable generation. Pre-upgrade reports have no completion document."""
    for database in list_databases(prefix):
        if not database.endswith(STATS_GENERATION_SUFFIX) or fetch_exact_data(database, STATS_COMPLETE_DOCUMENT):
            return database
    return None


def fetch_clickhouse_stats(prefix, user_id):
    """Read the user's report from one completed generation for this stat and range."""
    database = latest_completed_stats_database(prefix)
    if database is None:
        return None
    doc = fetch_exact_data(database, str(user_id))
    if doc is None:
        # A new publication may have retired the selected database between the two requests.
        current = latest_completed_stats_database(prefix)
        if current and current != database:
            doc = fetch_exact_data(current, str(user_id))
    return None if doc and doc.get("removed") else doc


def write_stats_batch_receipt(database: str, batch_index: int):
    _insert_stats_marker(database, f"{STATS_BATCH_PREFIX}{batch_index:012d}", {"batch_index": batch_index})


def complete_stats_publication(database: str, batch_count: int) -> bool:
    """Mark a generation complete when every expected batch has a durable receipt."""
    if fetch_exact_data(database, STATS_COMPLETE_DOCUMENT):
        return True
    response = _request("GET", f"{_database_path(database)}/_all_docs", params={
        "startkey": json.dumps(STATS_BATCH_PREFIX),
        "endkey": json.dumps(STATS_BATCH_PREFIX + "\ufff0"),
        "limit": batch_count + 1,
    })
    if response.status_code == 404:
        return False
    response.raise_for_status()
    receipts = response.json()["rows"]
    if len(receipts) != batch_count or any(
        row["id"] != f"{STATS_BATCH_PREFIX}{index:012d}" for index, row in enumerate(receipts)
    ):
        return False
    _insert_stats_marker(database, STATS_COMPLETE_DOCUMENT, {"batch_count": batch_count})
    return True


def _insert_stats_marker(database: str, document: str, fields: dict):
    response = _request("PUT", f"{_database_path(database)}/{document}", json=fields)
    if response.status_code != 409:  # Markers are immutable and may be replayed.
        response.raise_for_status()


class RetryableDocumentError(RuntimeError):
    """CouchDB temporarily failed an individual operation inside a bulk request."""


def _check_document_result(result):
    error = result.get("error")
    if error:
        message = f"CouchDB document {result.get('id')} failed: {error}"
        if error in {"timeout", "internal_server_error", "service_unavailable", "too_many_requests", "conflict"}:
            raise RetryableDocumentError(message)
        raise ValueError(message)


def insert_data(database: str, data: list[dict]):
    """ Insert the given data into the specified database. """
    with start_span(op="serializing", name="serialize data to json"):
        docs = orjson.dumps({"docs": data})

    with start_span(op="http", name="insert docs in couchdb using api"):
        bulk_path = f"{_database_path(database)}/_bulk_docs"
        response = _request("POST", bulk_path, data=docs, headers={"Content-Type": "application/json"})
        response.raise_for_status()

    with start_span(op="deserializing", name="checking response for conflicts"):
        conflict_doc_ids = []
        for doc_status in response.json():
            if doc_status.get("error") == "conflict":
                conflict_doc_ids.append(doc_status["id"])
            else:
                _check_document_result(doc_status)

        if not conflict_doc_ids:
            return

        conflict_docs = orjson.dumps({"docs": [{"id": doc_id} for doc_id in conflict_doc_ids]})

    with start_span(op="http", name="retrieving conflicts from database"):
        response = _request(
            "POST", f"{_database_path(database)}/_bulk_get",
            replayable=True,
            data=conflict_docs,
            headers={"Content-Type": "application/json"}
        )
        response.raise_for_status()

    with start_span(op="deserializing", name="processing conflicting revisions"):
        existing_docs = {}
        for result in response.json()["results"]:
            item = result["docs"][0]
            if "error" in item:
                _check_document_result(item["error"])
            existing_doc = item["ok"]
            existing_docs[existing_doc["_id"]] = existing_doc

        docs_to_update = []
        for doc in data:
            existing = existing_docs.get(doc["_id"])
            if existing is None:
                continue
            # A delayed stats batch can arrive after a newer update for the same user.
            if "stats_epoch" in doc and existing.get("stats_epoch", -1) >= doc["stats_epoch"]:
                continue
            doc["_rev"] = existing["_rev"]
            docs_to_update.append(doc)
        if not docs_to_update:
            return

    with start_span(op="serializing", name="serialize conflicting docs to update"):
        docs_to_update = orjson.dumps({"docs": docs_to_update})

    with start_span(op="http", name="retry updating conflicts in database"):
        response = _request("POST", bulk_path, data=docs_to_update, headers={"Content-Type": "application/json"})
        response.raise_for_status()
        for doc_status in response.json():
            _check_document_result(doc_status)


def try_insert_data(database: str, data: list[dict]):
    """ Try to insert data in the database if it exists, otherwise create the database and try again. """
    try:
        return insert_data(database, data)
    except requests.HTTPError as error:
        if error.response.status_code != 404:
            raise
    try:
        create_database(database)
    except requests.HTTPError as error:
        if error.response.status_code != 412:  # Another worker may have created it.
            raise
    insert_data(database, data)


def delete_data(database: str, doc_id: int | str):
    """ Delete the given document from couchdb database.

    Once a document is deleted, it will return a 404 if someone tries to fetch it afterwards. However,
    the document will still remain in the database. To actually remove the document from the database,
    look for the purge endpoint in couchdb docs.

    Args:
         database: the database to delete data from
         doc_id: the id of the document to delete
    """
    document_path = f"{_database_path(database)}/{doc_id}"
    response = _request("HEAD", document_path)
    response.raise_for_status()

    rev = json.loads(response.headers.get("ETag"))
    response = _request("DELETE", document_path, params={"rev": rev})
    response.raise_for_status()


def check_database_lock(database: str):
    """ Checks whether a database is "currently locked" by checking the existence of
     DATABASE_LOCK_FILE. A database is usually locked only during dumps.
    """
    response = _request("GET", f"{_database_path(database)}/{DATABASE_LOCK_FILE}")
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return True


def lock_database(database: str):
    """ 'Lock' the database so that it does not get deleted.

        Note that, this is not a couchdb feature but a way we made up to co-ordinate process in LB.
        The onus is the on other users to check for existence of the LOCK file before deleting a
        database.
    """
    # TODO: figure out why PUT works but POST fails with a weird referer header error
    response = _request("PUT", f"{_database_path(database)}/{DATABASE_LOCK_FILE}", json={})
    response.raise_for_status()


def unlock_database(database: str):
    """ 'Unlock' the database so that it can be cleaned up when needed. """
    delete_data(database, DATABASE_LOCK_FILE)


def dump_database(prefix: str, fp: BinaryIO):
    """ Dump the contents of the earliest database of the asked type.

        The earliest database of the type is chosen because its most probably the complete one while
        the same may not be true for latest one.

        Args:
            prefix: the string to match database names with
            fp: the text stream to dump the contents to
    """
    databases = list_databases(prefix)
    if not databases:
        return

    # get the older database for this stat type because it will likely be the complete one
    # the newer one is probably incomplete and that's why the old one has not been cleaned up yet.
    database = databases[-1]
    # check if the database is already locked from a previous failed dump attempt
    if not check_database_lock(database):
        lock_database(database)

    try:
        # Reuse connections across pages. _request handles retries across coordinators.
        with requests.Session() as http:
            database_path = _database_path(database)
            response = _request("GET", database_path, session=http, retry=_DUMP_RETRY)
            response.raise_for_status()
            total_docs = response.json()["doc_count"]

            all_docs_path = f"{database_path}/_all_docs"

            startkey_docid = None
            limit = 50
            for skip in range(0, total_docs, limit):
                params = {
                    "limit": limit,
                    "include_docs": True
                }
                if startkey_docid is not None:
                    params["startkey_docid"] = startkey_docid
                    params["skip"] = 1
                response = _request("GET", all_docs_path, session=http, retry=_DUMP_RETRY, params=params)
                response.raise_for_status()

                rows = orjson.loads(response.content)["rows"]
                for row in rows:
                    doc = row["doc"]
                    startkey_docid = doc.pop("_id", None)
                    doc.pop("key", None)
                    doc.pop("_rev", None)
                    doc.pop("_revisions", None)

                    if not doc:
                        continue

                    fp.write(orjson.dumps(doc, option=orjson.OPT_APPEND_NEWLINE))
    finally:
        unlock_database(database)
