import json
from datetime import timezone

from sqlalchemy import text


def _with_validation_counts(metadata):
    """Ensure metadata dict includes attempted/success counters with sensible defaults."""
    metadata = dict(metadata or {})
    metadata.setdefault("attempted_count", 0)
    metadata.setdefault("success_count", 0)
    return metadata


def create_import_task(db_conn, user_id, service, from_date, to_date, file_path, filename, user_timezone=None):
    """ Create a new import task for the specified user.

        Note, this method does not commit so that the API can delete the uploaded file again
        if the task cannot be created.
    """
    query = """\
        INSERT INTO user_data_import (user_id, service, from_date, to_date, file_path, metadata)
        VALUES (:user_id, :service, :from_date, :to_date, :file_path, :metadata)
        RETURNING id, service, created, file_path, metadata"""
    result = db_conn.execute(text(query), {
        "user_id": user_id,
        "service": service,
        "from_date": from_date,
        "to_date": to_date,
        "file_path": file_path,
        "metadata": json.dumps({
            "status": "waiting",
            "progress": "Your data import will start soon.",
            "filename": filename,
            "attempted_count": 0,
            "success_count": 0,
            **({"user_timezone": user_timezone} if user_timezone else {})
        })
    })
    import_task = result.first()

    if import_task is not None:
        query = "INSERT INTO background_tasks (user_id, task, metadata) VALUES (:user_id, :task, :metadata)"
        db_conn.execute(text(query), {
            "user_id": user_id,
            "task": "import_listens",
            "metadata": json.dumps({"import_id": import_task.id})
        })

        return {
            "import_id": import_task.id,
            "service": import_task.service,
            "created": import_task.created.isoformat(),
            "metadata": _with_validation_counts(import_task.metadata),
            "file_path": import_task.file_path,
        }

    return None


def backfill_wait_message(db_conn, user_id, what):
    """ Explain why the user's waiting export or import has not started, if a Last.fm backfill holds it up.

    A user's background tasks run one at a time in the order they were queued, so a backfill chunk backing
    off after an error holds up whatever the user queued after it until it retries.

    Args:
        what: the user's word for the waiting task, e.g. "export"

    Returns:
        the message to show in place of the task's progress, or None if nothing holds it up
    """
    retry_at = db_conn.execute(text("""
        SELECT min(due_at)
          FROM background_tasks
         WHERE user_id = :user_id
           AND task = 'lastfm_backfill'
           AND claimed_at IS NULL
           AND failed_at IS NULL
           AND due_at > now()
    """), {"user_id": user_id}).scalar()
    if retry_at is None:
        return None
    return (f"Waiting for your Last.fm history import, which ran into an error and retries at "
            f"{retry_at.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC. Your {what} starts after it.")
