from datetime import datetime, timedelta, timezone
from typing import Optional, Union

from sqlalchemy import text

from data.model.external_service import ExternalServiceType
import sqlalchemy
import json


def update_latest_listened_at(db_conn, user_id: int, service: ExternalServiceType, timestamp: Union[int, float],
                              checkpoint: dict | None = None, *, advance_only: bool = False):
    """ Update the timestamp of the last listen imported for the user with
    specified LB user ID.

    Args:
        db_conn: database connection
        user_id (int): the ListenBrainz row ID of the user
        service (data.model.ExternalServiceType): service to update latest listen timestamp for
        timestamp (int): the unix timestamp of the latest listen imported for the user
        checkpoint: private importer state. Pass {} to clear it. A timestamp-only
            advance preserves it, while resetting the timestamp clears it.
        advance_only: ignore equal or older timestamps, including when a concurrent
            import has just saved a new checkpoint.
    """
    db_conn.execute(sqlalchemy.text("""
        INSERT INTO listens_importer (user_id, service, last_updated, latest_listened_at, status)
             VALUES (:user_id, :service, now(), :timestamp, :status)
        ON CONFLICT (user_id, service)
          DO UPDATE
                SET last_updated = now()
                  , latest_listened_at = :timestamp
                  , status = CASE
                        WHEN :timestamp_only AND EXCLUDED.latest_listened_at > listens_importer.latest_listened_at
                            THEN listens_importer.status
                        WHEN EXCLUDED.status IS NULL THEN listens_importer.status - '_checkpoint'
                        ELSE COALESCE(listens_importer.status, '{}'::jsonb) || EXCLUDED.status
                    END
              WHERE NOT :advance_only
                 OR listens_importer.latest_listened_at IS NULL
                 OR EXCLUDED.latest_listened_at > listens_importer.latest_listened_at
        """), {
            'user_id': user_id,
            'service': service.value,
            'timestamp': datetime.fromtimestamp(timestamp, timezone.utc),
            'advance_only': advance_only,
            'timestamp_only': checkpoint is None,
            'status': json.dumps({"_checkpoint": checkpoint}) if checkpoint else None,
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
             , NULLIF(status - '_checkpoint', '{}'::jsonb) AS status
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
     RETURNING id, claimed_at
    """), {
        "service": service.value,
        "batch_size": batch_size,
        "claim_timeout": claim_timeout,
    })
    claims = result.all()
    db_conn.commit()

    if not claims:
        return []

    # Phase 2: fetch full user data for claimed rows
    result = db_conn.execute(text("""
        SELECT external_service_oauth.user_id
             , external_service_oauth.id AS oauth_id
             , external_service_oauth.last_updated AS oauth_updated
             , listens_importer.id AS importer_id
             , listens_importer.claimed_at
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
           AND listens_importer.claimed_at = :claimed_at
    """), {"claimed_ids": [claim.id for claim in claims], "claimed_at": claims[0].claimed_at})
    users = [dict(row) for row in result.mappings()]
    db_conn.rollback()
    return users


def release_user_claims(db_conn, user_ids: list[int], service, touch_last_updated=True, *, claimed_at=None):
    """ Release claims for the given users.

    Pass touch_last_updated=False for users released without being processed
    (e.g. on worker shutdown) so they keep their place in the queue.
    Pass claimed_at to leave rows reclaimed by a different worker alone.
    """
    if not user_ids:
        return

    db_conn.execute(text("""
        UPDATE listens_importer
           SET claimed_at = NULL
             , last_updated = CASE WHEN :touch_last_updated THEN now() ELSE last_updated END
         WHERE user_id = ANY(:user_ids)
           AND service = :service
           AND (:claimed_at IS NULL OR claimed_at = :claimed_at)
    """), {
        "user_ids": user_ids,
        "service": service.value,
        "touch_last_updated": touch_last_updated,
        "claimed_at": claimed_at,
    })
    db_conn.commit()


def lock_import(db_conn, user: dict) -> bool:
    """Lock the claimed account and cursor until the caller saves progress or rolls back."""
    # Settings saves take the OAuth lock first. A username change keeps the same row ID.
    return db_conn.execute(text("""
        WITH account AS (
            SELECT id
              FROM external_service_oauth
             WHERE id = :oauth_id
               AND user_id = :user_id
               AND external_user_id = :external_user_id
               AND last_updated = :oauth_updated
               FOR UPDATE
        )
        SELECT id
          FROM listens_importer
         WHERE id = :importer_id
           AND external_service_oauth_id = (SELECT id FROM account)
           AND claimed_at = :claimed_at
           AND latest_listened_at IS NOT DISTINCT FROM :latest_listened_at
           FOR UPDATE
    """), user).scalar() is not None


def update_status(
    db_conn,
    user_id: int,
    service: ExternalServiceType,
    state: str,
    listens_count: int,
    error: dict = None,
    *,
    latest_listened_at: datetime | None = None,
    checkpoint: dict | None = None,
):
    """
        Update status information for a user's import.

    Args:
        db_conn: database connection
        user_id: ListenBrainz row ID of the user
        service: ExternalServiceType enum of the service
        state: Import status of that service
        listens_count: Number of listens imported
        error: optional error dict with 'message' (str) and 'retry' (bool) fields
        latest_listened_at: optional cursor to commit with this batch
        checkpoint: private matching state, or None to preserve the current checkpoint
    """

    status = {"state": state, "count": listens_count}
    if checkpoint:
        status["_checkpoint"] = checkpoint
    params = {
        "status": json.dumps(status),
        "keep_checkpoint": checkpoint is None,
        "latest_listened_at": latest_listened_at,
        "error": json.dumps(error) if error else None,
        "service": service.value,
        "user_id": user_id,
    }

    query = """
        UPDATE listens_importer
           SET status = CASE WHEN :keep_checkpoint AND status ? '_checkpoint' THEN status || CAST(:status AS jsonb)
                             ELSE CAST(:status AS jsonb) END
             , latest_listened_at = COALESCE(:latest_listened_at, latest_listened_at)
             , last_updated = now()
             , error = :error
         WHERE user_id = :user_id
           AND service = :service
    """

    db_conn.execute(text(query), params)
    db_conn.commit()


