import json
import re
from typing import BinaryIO

import requests
import orjson
from requests.adapters import HTTPAdapter
from sentry_sdk import start_span

from urllib3 import Retry

# stat type followed by a underscore followed by a date in YYYYMMDD format
DATABASE_NAME_PATTERN = re.compile(r"([a-zA-Z]+)_(\w+)_(\d{8})")

DATABASE_LOCK_FILE = "LOCK"

_user = None
_admin_key = None
_host = None
_port = None
_database_prefix = ""


def init(user, password, host, port, database_prefix):
    """
    Initialize config to connect to couchdb instance.
    
    Args:
        user: couchdb admin user name
        password: couchdb admin password
        host: couchdb service host
        port: couchdb service port
        database_prefix: prefix to apply to all application couchdb database names
    """
    global _user, _admin_key, _host, _port, _database_prefix
    _user = user
    _admin_key = password
    _host = host
    _port = port
    _database_prefix = database_prefix


def get_base_url():
    return f"http://{_user}:{_admin_key}@{_host}:{_port}"


def _add_database_prefix(database: str):
    return f"{_database_prefix}{database}"


def _remove_database_prefix(database: str):
    if _database_prefix and database.startswith(_database_prefix):
        return database[len(_database_prefix):]
    return database


def _get_database_url(database: str):
    return f"{get_base_url()}/{_add_database_prefix(database)}"


def create_database(database: str):
    """ Create a couchdb database with the given name.

    For example, if prefix is artists_weekly and the day is 2022-07-10 then the newly
    created couchdb database will be named artists_weekly_20220710.

    Args:
         database: the database's name
    """
    databases_url = _get_database_url(database)
    response = requests.put(databases_url)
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
    response = requests.get(f"{get_base_url()}/_all_dbs", params=params)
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
            response = requests.delete(_get_database_url(database))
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
        document_url = f"{_get_database_url(database)}/{user_id}"
        response = requests.get(document_url)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        return response.json()

    return None


def fetch_exact_data(database: str, document_id: str):
    """ Retrieve data from couchdb for the exact given database and document id.
    Args:
         database: the database name to retrieve data from
         document_id: the document_id to retrieve data for
    """
    document_url = f"{_get_database_url(database)}/{document_id}"
    response = requests.get(document_url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def fetch_clickhouse_stats(prefix, user_id):
    """Read the user's report from the current database for this stat and range."""
    database = latest_database(prefix)
    if database is None:
        return None
    doc = fetch_exact_data(database, str(user_id))
    return None if doc and doc.get("removed") else doc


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
        couchdb_url = f"{_get_database_url(database)}/_bulk_docs"
        response = requests.post(couchdb_url, data=docs, headers={"Content-Type": "application/json"})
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
        response = requests.post(
            f"{_get_database_url(database)}/_bulk_get",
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
        response = requests.post(couchdb_url, data=docs_to_update, headers={"Content-Type": "application/json"})
        response.raise_for_status()
        for doc_status in response.json():
            _check_document_result(doc_status)


def try_insert_data(database: str, data: list[dict]):
    """ Try to insert data in the database if it exists, otherwise create the database and try again. """
    try:
        insert_data(database, data)
    except Exception:
        create_database(database)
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
    document_url = f"{_get_database_url(database)}/{doc_id}"
    response = requests.head(document_url)
    response.raise_for_status()

    rev = json.loads(response.headers.get("ETag"))
    response = requests.delete(document_url, params={"rev": rev})
    response.raise_for_status()


def check_database_lock(database: str):
    """ Checks whether a database is "currently locked" by checking the existence of
     DATABASE_LOCK_FILE. A database is usually locked only during dumps.
    """
    url = f"{_get_database_url(database)}/{DATABASE_LOCK_FILE}"
    response = requests.get(url)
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
    document_url = f"{_get_database_url(database)}/{DATABASE_LOCK_FILE}"
    # TODO: figure out why PUT works but POST fails with a weird referer header error
    response = requests.put(document_url, json={})
    response.raise_for_status()


def unlock_database(database: str):
    """ 'Unlock' the database so that it can be cleaned up when needed. """
    delete_data(database, DATABASE_LOCK_FILE)


def _assert_status_hook(r, *args, **kwargs):
    r.raise_for_status()


def _get_requests_session():
    """ Configure a requests session for enforcing common retry strategy and status hooks during dumps. """
    retry_strategy = Retry(
        total=3,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["HEAD", "GET", "OPTIONS"]
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    http = requests.Session()
    http.hooks["response"] = [_assert_status_hook]
    http.mount("https://", adapter)
    http.mount("http://", adapter)
    return http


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
        with _get_requests_session() as http:
            database_url = _get_database_url(database)
            response = http.get(database_url)
            total_docs = response.json()["doc_count"]

            all_docs_url = f"{database_url}/_all_docs"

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
                response = http.get(all_docs_url, params=params)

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
