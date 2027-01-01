import os
import uuid

from flask import Blueprint, current_app, jsonify, request
from psycopg2 import DatabaseError
from sqlalchemy import text
from datetime import datetime, timezone

from werkzeug.utils import secure_filename

from listenbrainz.background.listens_importer.storage import delete_import_file, upload_import_file
from listenbrainz.db.background import _with_validation_counts
from listenbrainz.webserver import db_conn
from listenbrainz.webserver.decorators import web_listenstore_needed, crossdomain
from brainzutils.ratelimit import ratelimit
from listenbrainz.db import background
from listenbrainz.webserver.errors import APIInternalServerError, APINotFound, APIBadRequest, APIUnauthorized
from listenbrainz.webserver.utils import REJECT_LISTENS_WITHOUT_EMAIL_ERROR, REJECT_LISTENS_FROM_PAUSED_USER_ERROR
from listenbrainz.webserver.views.api_tools import validate_auth_header

import_api_bp = Blueprint("import_listens_api_v1", __name__)


def _validate_datetime_param(param, default=None):
    value = request.form.get(param)
    if not value:
        return default
    try:
        value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value
    except (TypeError, ValueError):
        raise APIBadRequest(f"Invalid {param} format!")


def _explain_waiting(user_id, imports):
    """ Tell the user why a waiting import hasn't started, if a Last.fm backfill holds it up. """
    if any(im["metadata"].get("status") == "waiting" for im in imports):
        message = background.backfill_wait_message(db_conn, user_id, "import")
        if message:
            for im in imports:
                if im["metadata"].get("status") == "waiting":
                    im["metadata"]["progress"] = message
    return imports


@import_api_bp.post("/")
@web_listenstore_needed
@crossdomain
@ratelimit()
def create_import_task():
    """ Add a request to upload files and create a background task for the importer """
    user = validate_auth_header(fetch_email=True, scopes=["listenbrainz:submit-listens"])

    if current_app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"] and not user["email"]:
        raise APIUnauthorized(REJECT_LISTENS_WITHOUT_EMAIL_ERROR)

    if user["is_paused"]:
        raise APIUnauthorized(REJECT_LISTENS_FROM_PAUSED_USER_ERROR)

    uploaded_file = request.files.get("file")
    if not uploaded_file:
        raise APIBadRequest("No file uploaded!")

    service = request.form.get("service")
    if not service:
        raise APIBadRequest("No service selected!")
    service = service.lower()

    allowed_services = ["spotify", "listenbrainz", "librefm", "maloja", "panoscrobbler", "audioscrobbler", "spinitron"]
    if service not in allowed_services:
        raise APIBadRequest("This service is not supported!")

    from_date = _validate_datetime_param("from_date", datetime.fromtimestamp(0, timezone.utc))
    to_date = _validate_datetime_param("to_date", datetime.now(timezone.utc))

    user_timezone = request.form.get("timezone", "").strip()
    if not user_timezone:
        user_timezone = None

    filename = uploaded_file.filename
    if not filename:
        raise APIBadRequest("Invalid file name!")

    allowed_extensions = [".zip", ".csv", ".json", ".jsonl", ".log"]
    extension = os.path.splitext(filename)[1].lower()
    if extension not in allowed_extensions:
        raise APIBadRequest("File type not allowed!")

    if service in {"spotify", "listenbrainz"} and extension != ".zip":
        raise APIBadRequest("Only zip files are allowed for this service!")
    if service == "librefm" and extension != ".csv":
        raise APIBadRequest("Only csv files are allowed for this service!")
    if service == "panoscrobbler" and extension != ".jsonl":
        raise APIBadRequest("Only JSONL files are allowed for this service!")
    if service == "maloja" and extension != ".json":
        raise APIBadRequest("Only JSON files are allowed for this service!")
    if service == "audioscrobbler" and extension != ".log":
        raise APIBadRequest("Only .log files are allowed for this service!")
    if service == "spinitron" and extension != ".csv":
        raise APIBadRequest("Only csv files are allowed for this service!")

    # add a unique ID to the filename to avoid collisions
    saved_filename = str(uuid.uuid4()) + "-" + secure_filename(filename)

    try:
        query = """
            SELECT id FROM user_data_import
             WHERE user_id = :user_id AND service = :service
               AND metadata->>'status' IN ('waiting', 'in_progress');
        """
        result = db_conn.execute(text(query), {
            "user_id": user["id"],
            "service": service,
        })
        check_existing = result.first()
        if check_existing is not None:
            raise APIBadRequest("An import task is already in progress!")
        # the file can be a few hundred megabytes, uploading it must not hold a transaction
        # (and the pooled connection it is checked out on) open for the entire transfer
        db_conn.rollback()

        try:
            upload_import_file(saved_filename, uploaded_file)
        except Exception:
            current_app.logger.error("Error while uploading import file: %s", saved_filename, exc_info=True)
            raise APIInternalServerError("Error while uploading the file, please try again later.")

        try:
            result = background.create_import_task(
                db_conn,
                user_id=user["id"],
                service=service,
                from_date=from_date,
                to_date=to_date,
                file_path=saved_filename,
                user_timezone=user_timezone,
                filename=filename
            )
            db_conn.commit()
        except Exception:
            # the uploaded file belongs to no import, do not leave it behind in the bucket
            db_conn.rollback()
            delete_import_file(saved_filename)
            raise

        return jsonify(result)

    except DatabaseError:
        current_app.logger.error("Error while creating import user data task: %s", user["musicbrainz_id"], exc_info=True)
        raise APIInternalServerError(f"Error while creating import user data task {user['musicbrainz_id']}, please try again later.")
    

@import_api_bp.get("/<import_id>/")
@web_listenstore_needed
@crossdomain
@ratelimit()
def get_import_task(import_id):
    """ Retrieve the requested import's data if it belongs to the specified user """
    user = validate_auth_header()
    result = db_conn.execute(
        text("SELECT * FROM user_data_import WHERE user_id = :user_id AND id = :import_id"),
        {"user_id": user["id"], "import_id": import_id}
    )
    row = result.first()
    if row is None:
        raise APINotFound("Import not found")
    return jsonify(_explain_waiting(user["id"], [{
        "import_id": row.id,
        "service": row.service,
        "created": row.created.isoformat(),
        "metadata": _with_validation_counts(row.metadata),
        "to_date": row.to_date.isoformat(),
        "from_date": row.from_date.isoformat(),
    }])[0])


@import_api_bp.get("/list/")
@web_listenstore_needed
@crossdomain
@ratelimit()
def list_import_tasks():
    """ Retrieve the all import tasks for the current user """
    user = validate_auth_header()
    result = db_conn.execute(
        text("SELECT * FROM user_data_import WHERE user_id = :user_id ORDER BY created DESC"),
        {"user_id": user["id"]}
    )
    rows = result.mappings().all()
    return jsonify(_explain_waiting(user["id"], [{
        "import_id": row.id,
        "service": row.service,
        "created": row.created.isoformat(),
        "metadata": _with_validation_counts(row.metadata),
        "to_date": row.to_date.isoformat(),
        "from_date": row.from_date.isoformat(),
    } for row in rows]))


@import_api_bp.post("/cancel/<import_id>/")
@web_listenstore_needed
@crossdomain
@ratelimit()
def delete_import_task(import_id):
    """ Cancel the specified import in progress """
    user = validate_auth_header()
    result = db_conn.execute(
        text("DELETE FROM user_data_import WHERE user_id = :user_id AND id = :import_id AND metadata->>'status' IN ('waiting') RETURNING file_path"),
        {"user_id": user["id"], "import_id": import_id}
    )
    row = result.first()
    if row is not None:
        db_conn.execute(
            text("DELETE FROM background_tasks WHERE user_id = :user_id AND (metadata->>'import_id')::int = :import_id"),
            {"user_id": user["id"], "import_id": import_id}
        )
        delete_import_file(row.file_path)
        db_conn.commit()
        return jsonify({"success": True})
    else:
        raise APINotFound("Import not found or is already being processed.")
