from datetime import datetime, timedelta, timezone
from typing import Optional, Union

from sqlalchemy import text

from data.model.external_service import ExternalServiceType
import sqlalchemy
import json


def update_latest_listened_at(db_conn, user_id: int, service: ExternalServiceType, timestamp: Union[int, float]):
    """ Update the timestamp of the last listen imported for the user with
    specified LB user ID.

    Args:
        db_conn: database connection
        user_id (int): the ListenBrainz row ID of the user
        service (data.model.ExternalServiceType): service to update latest listen timestamp for
        timestamp (int): the unix timestamp of the latest listen imported for the user
    """
    db_conn.execute(sqlalchemy.text("""
        INSERT INTO listens_importer (user_id, service, last_updated, latest_listened_at)
             VALUES (:user_id, :service, now(), :timestamp)
        ON CONFLICT (user_id, service)
          DO UPDATE 
                SET last_updated = now()
                  , latest_listened_at = :timestamp
        """), {
            'user_id': user_id,
            'service': service.value,
            'timestamp': datetime.fromtimestamp(timestamp, timezone.utc),
        })
    db_conn.commit()


def get_import_status(db_conn, user_id: int, service: ExternalServiceType) -> dict:
    """ Returns the timestamp of the last listen imported for the user with
    specified LB user ID from the given service.

    Args:
        db_conn: database connection
        user_id: the ListenBrainz row ID of the user
        service: service to update latest listen timestamp for
    Returns:
        a dict containing the latest listen unix timestamp and status information for
        the user, if any, otherwise None.
    """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT latest_listened_at
             , status
             , error
          FROM listens_importer
         WHERE user_id = :user_id
           AND service = :service
        """), {
            "user_id": user_id,
            "service": service.value,
        })
    row = result.fetchone()
    if row is None:
        return {"status": None, "latest_listened_at": 0}

    return {
        "status": row.status,
        "latest_listened_at": int(row.latest_listened_at.timestamp()) if row.latest_listened_at is not None else 0,
        "error": row.error,
    }


def get_active_users_to_process(db_conn, service, exclude_error=False) -> list[dict]:
    """ Returns a list of users whose listens should be imported from the external service.
    """
    filters = ["external_service_oauth.service = :service"]
    # always exclude users with non-retryable errors
    if exclude_error:
        filters.append("error IS NULL")
    else:
        filters.append("(error IS NULL OR (error->>'retry')::boolean)")
    filter_str = " AND ".join(filters)

    result = db_conn.execute(text(f"""
        SELECT external_service_oauth.user_id
             , "user".musicbrainz_id
             , "user".musicbrainz_row_id
             , access_token
             , refresh_token
             , listens_importer.last_updated
             , token_expires
             , scopes
             , latest_listened_at
             , status
             , external_service_oauth.external_user_id
             , error
             , is_paused
          FROM external_service_oauth
          JOIN "user"
            ON "user".id = external_service_oauth.user_id
          JOIN listens_importer
            ON listens_importer.external_service_oauth_id = external_service_oauth.id
         WHERE {filter_str}
      ORDER BY latest_listened_at DESC NULLS LAST
    """), {"service": service.value})
    users = [row for row in result.mappings()]
    db_conn.rollback()
    return users


DEFAULT_CLAIM_TIMEOUT = timedelta(hours=12)

def claim_users_to_process(db_conn, service, batch_size=50, exclude_error=False,
                           claim_timeout: timedelta = DEFAULT_CLAIM_TIMEOUT) -> list[dict]:
    """ Claim a batch of users for import processing using SKIP LOCKED.

    Uses FOR UPDATE SKIP LOCKED so multiple workers safely distribute users.
    A claim expires after claim_timeout so crashed workers' users get
    auto-reclaimed.
    """
    filters = [
        "external_service_oauth.service = :service",
        "NOT is_paused",
        "(listens_importer.claimed_at IS NULL OR listens_importer.claimed_at < now() - :claim_timeout)"
    ]
    if exclude_error:
        filters.append("error IS NULL")
    else:
        filters.append("(error IS NULL OR (error->>'retry')::boolean)")
    filter_str = " AND ".join(filters)

    # Phase 1: claim — lock rows briefly, mark claimed_at, commit
    result = db_conn.execute(text(f"""
        WITH claimable AS (
            SELECT listens_importer.id
              FROM external_service_oauth
              JOIN "user"
                ON "user".id = external_service_oauth.user_id
              JOIN listens_importer
                ON listens_importer.external_service_oauth_id = external_service_oauth.id
             WHERE {filter_str}
          ORDER BY listens_importer.last_updated ASC NULLS FIRST
                 , listens_importer.latest_listened_at ASC NULLS FIRST
             LIMIT :batch_size
               FOR UPDATE OF listens_importer SKIP LOCKED
        )
        UPDATE listens_importer
           SET claimed_at = now()
         WHERE id IN (SELECT id FROM claimable)
     RETURNING id
    """), {
        "service": service.value,
        "batch_size": batch_size,
        "claim_timeout": claim_timeout,
    })
    claimed_ids = [row.id for row in result]
    db_conn.commit()

    if not claimed_ids:
        return []

    # Phase 2: fetch full user data for claimed rows
    result = db_conn.execute(text("""
        SELECT external_service_oauth.user_id
             , external_service_oauth.id AS external_service_oauth_id
             , "user".musicbrainz_id
             , "user".musicbrainz_row_id
             , access_token
             , refresh_token
             , listens_importer.last_updated
             , token_expires
             , scopes
             , latest_listened_at
             , status
             , external_service_oauth.external_user_id
             , error
          FROM external_service_oauth
          JOIN "user"
            ON "user".id = external_service_oauth.user_id
          JOIN listens_importer
            ON listens_importer.external_service_oauth_id = external_service_oauth.id
         WHERE listens_importer.id = ANY(:claimed_ids)
    """), {"claimed_ids": claimed_ids})
    users = [dict(row) for row in result.mappings()]
    db_conn.rollback()
    return users


# first key of the two-key advisory lock that serializes queuing a user's imports against cancelling them
USER_IMPORTS_LOCK = 1


def lock_user_imports(db_conn, user_id: int):
    """ Take the user's imports lock until the end of the current transaction.

    Queuing a backfill chunk and cancelling a user's imports for a delete both take it, so a delete
    queued at the same moment either sees the new chunk and cancels it, or is seen by it.
    """
    db_conn.execute(text("SELECT pg_advisory_xact_lock(:lock, :user_id)"), {"lock": USER_IMPORTS_LOCK, "user_id": user_id})


DELETE_PENDING = """
    EXISTS (
        SELECT 1
          FROM background_tasks
         WHERE user_id = :user_id
           AND task IN ('delete_listens', 'delete_user')
           AND failed_at IS NULL
    )
"""


def queue_backfill(db_conn, user_id: int, metadata: dict):
    """ Queue a backfill chunk for the user, unless a delete of their listens or account is pending.

    Does not commit, the caller commits it together with the change that hands the window over.
    """
    lock_user_imports(db_conn, user_id)
    db_conn.execute(text(f"""
        INSERT INTO background_tasks (user_id, task, metadata)
             SELECT :user_id, 'lastfm_backfill', :metadata
              WHERE NOT {DELETE_PENDING}
    """), {"user_id": user_id, "metadata": json.dumps(metadata)})


def is_delete_pending(db_conn, user_id: int) -> bool:
    """ Whether a delete of the user's listens or account is queued or running. """
    pending = db_conn.execute(text(f"SELECT {DELETE_PENDING}"), {"user_id": user_id}).scalar()
    db_conn.rollback()
    return pending


def fail_backfill_chunk(db_conn, task_row, reason: str):
    """ Mark a backfill chunk that can't go on as failed, keeping its row as the record of the window left.

    The live importer takes that window back on its next poll, see take_back_failed_backfills.
    """
    db_conn.execute(text("""
        UPDATE background_tasks
           SET claimed_at = NULL, failed_at = now(), last_error = :reason
         WHERE id = :id AND claimed_at = :claimed_at
    """), {"reason": reason, "id": task_row.id, "claimed_at": task_row.claimed_at})
    db_conn.commit()


def take_back_failed_backfills(db_conn, user_id: int, service: ExternalServiceType, external_user_id: str) -> Optional[datetime]:
    """ Remove the user's failed backfills and move their cursor back to just before the earliest window.

    Called by the live importer while it holds the user's claim, so nothing else moves the cursor meanwhile.
    It then finds the gap again and imports it or hands it off; listens imported twice are dropped on insert.
    Failed backfills of another Last.fm account (the user connected a different one) are just removed.

    Returns:
        the cursor after the move, or None if this account had no failed backfills
    """
    result = db_conn.execute(text("""
        WITH failed AS (
            DELETE FROM background_tasks
             WHERE user_id = :user_id
               AND task = 'lastfm_backfill'
               AND failed_at IS NOT NULL
               AND metadata->>'service' = :service
         RETURNING metadata
        ), start AS (
            SELECT min((metadata->>'from')::bigint) AS from_ts
              FROM failed
             WHERE metadata->>'external_user_id' = :external_user_id
        )
        UPDATE listens_importer
           SET latest_listened_at = LEAST(latest_listened_at, to_timestamp(start.from_ts - 1))
          FROM start
         WHERE user_id = :user_id
           AND service = :service
           AND start.from_ts IS NOT NULL
     RETURNING latest_listened_at
    """), {"user_id": user_id, "service": service.value, "external_user_id": external_user_id})
    row = result.first()
    db_conn.commit()
    return row.latest_listened_at if row else None


def get_user_for_backfill(db_conn, user_id: int, service: ExternalServiceType) -> Optional[dict]:
    """ Return the user's connection with the fields the backfill needs, or None if they disconnected. """
    result = db_conn.execute(text("""
        SELECT external_service_oauth.user_id
             , external_service_oauth.id AS external_service_oauth_id
             , "user".is_paused
             , "user".musicbrainz_id
             , latest_listened_at
             , status
             , external_service_oauth.external_user_id
             , error
          FROM external_service_oauth
          JOIN "user"
            ON "user".id = external_service_oauth.user_id
          JOIN listens_importer
            ON listens_importer.external_service_oauth_id = external_service_oauth.id
         WHERE external_service_oauth.user_id = :user_id
           AND external_service_oauth.service = :service
    """), {"user_id": user_id, "service": service.value})
    row = result.mappings().first()
    db_conn.rollback()
    return dict(row) if row else None


def finish_backfill_chunk(db_conn, task_row, service: ExternalServiceType, imported: int,
                          next_metadata: Optional[dict]):
    """ Remove a finished chunk's row, count its listens and queue the next chunk, in one transaction.

    The row is removed only if this run still holds its claim. A chunk released meanwhile (shutdown,
    claim timeout) runs again from the same window, so this run must change nothing, or the backfill
    would fork into two chains.

    Args:
        task_row: the claimed background_tasks row of the chunk
        imported: the number of listens the chunk submitted
        next_metadata: the window left to import, or None if the backfill is done
    """
    user_id = task_row.user_id
    removed = db_conn.execute(text(
        "DELETE FROM background_tasks WHERE id = :id AND claimed_at = :claimed_at"
    ), {"id": task_row.id, "claimed_at": task_row.claimed_at})
    if removed.rowcount != 1:
        db_conn.rollback()
        return
    if next_metadata is not None:
        queue_backfill(db_conn, user_id, next_metadata)
    db_conn.execute(text("""
        UPDATE listens_importer
           SET status = jsonb_build_object(
                    'state', CAST(:state AS text),
                    'count', COALESCE((status->>'count')::int, 0) + :imported
               )
         WHERE user_id = :user_id
           AND service = :service
    """), {
        "state": "Importing" if next_metadata is not None else "Synced",
        "imported": imported,
        "user_id": user_id,
        "service": service.value,
    })
    db_conn.commit()


def release_user_claims(db_conn, user_ids: list[int], service, touch_last_updated=True):
    """ Release claims for the given users.

    Pass touch_last_updated=False for users released without being processed
    (e.g. on worker shutdown) so they keep their place in the queue.
    """
    if not user_ids:
        return

    db_conn.execute(text("""
        UPDATE listens_importer
           SET claimed_at = NULL
             , last_updated = CASE WHEN :touch_last_updated THEN now() ELSE last_updated END
         WHERE user_id = ANY(:user_ids)
           AND service = :service
    """), {"user_ids": user_ids, "service": service.value, "touch_last_updated": touch_last_updated})
    db_conn.commit()


def update_status(
    db_conn,
    user_id: int,
    service: ExternalServiceType,
    state: Optional[str],
    listens_count: Optional[int],
    error: dict = None,
    added: int = 0,
):
    """
        Update status information for a user's import.

    Args:
        db_conn: database connection
        user_id: ListenBrainz row ID of the user
        service: ExternalServiceType enum of the service
        state: Import status of that service, or None for Importing while a Last.fm backfill of the user
            is pending and Synced otherwise, decided in this statement so a backfill finishing meanwhile counts
        listens_count: Number of listens imported, or None to keep the stored count
        error: optional error dict with 'message' (str) and 'retry' (bool) fields
        added: listens to add to the count; added in SQL, so a Last.fm backfill counting its chunks
            meanwhile isn't overwritten
    """

    params = {
        "state": state,
        "count": listens_count,
        "added": added,
        "error": json.dumps(error) if error else None,
        "service": service.value,
        "user_id": user_id,
    }

    query = """
        UPDATE listens_importer
           SET status = jsonb_build_object(
                    'state', COALESCE(CAST(:state AS text), CASE WHEN EXISTS (
                                 SELECT 1
                                   FROM background_tasks bt
                                  WHERE bt.user_id = listens_importer.user_id
                                    AND bt.task = 'lastfm_backfill'
                                    AND bt.failed_at IS NULL
                                    AND bt.metadata->>'service' = :service
                             ) THEN 'Importing' ELSE 'Synced' END),
                    'count', COALESCE(CAST(:count AS int), (status->>'count')::int, 0) + :added
               )
             , last_updated = now()
             , error = :error
         WHERE user_id = :user_id
           AND service = :service
    """

    db_conn.execute(text(query), params)
    db_conn.commit()


