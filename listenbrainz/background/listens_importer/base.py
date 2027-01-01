import csv
import json
import tempfile
import zipfile
from abc import ABC, abstractmethod
from datetime import datetime
from io import TextIOWrapper
from typing import Any, Iterator
from zipfile import ZipFile

from flask import current_app
from sqlalchemy.sql.expression import text
from werkzeug.exceptions import InternalServerError, ServiceUnavailable

from listenbrainz import synapse_client
from listenbrainz.background.listens_importer.storage import delete_import_file, download_import_file, \
    FINISHED_STATUSES
from listenbrainz.db import user as db_user
from listenbrainz.domain.external_service import ExternalServiceError
from listenbrainz.webserver.errors import ImportFailedError, ListenValidationError
from listenbrainz.webserver.models import SubmitListenUserMetadata
from listenbrainz.webserver.views.api_tools import insert_payload, LISTEN_TYPE_IMPORT, validate_listen

BATCH_SIZE = 1000
FILE_SIZE_LIMIT = 524288000  # 500 MB
IMPORTER_NAME = "ListenBrainz Archive Importer"


def update_import_task(db_conn, import_id: int, **kwargs):
    """Update import task status and progress."""
    query = text("""
                 UPDATE user_data_import
                 SET metadata = metadata || (:metadata)::jsonb
                 WHERE id = :import_id
                 """)
    db_conn.execute(query, {
        "metadata": json.dumps(kwargs),
        "import_id": import_id
    })
    db_conn.commit()


def failure_reason(error: Exception) -> str:
    """ Return the reason code for a failed import, to show in the user's notification. """
    if isinstance(error, ImportFailedError):
        return error.reason
    # A malformed file raises one of these. Storage, database and submission errors don't.
    if isinstance(error, (ValueError, KeyError, csv.Error, zipfile.BadZipFile)):
        return "file_invalid"
    return "internal_error"


class BaseListensImporter(ABC):
    """Abstract base class for listens importers."""

    def __init__(self, db_conn, listens_conn):
        self.db_conn = db_conn
        self.listens_conn = listens_conn
        self.batch_size = BATCH_SIZE
        self.file_size_limit = FILE_SIZE_LIMIT
        self.importer_name = IMPORTER_NAME

    def import_listens(self, user_id: int, import_task: dict[str, Any]) -> None:
        """Main entry point for importing listens.

        Retrieves import task from database, processes the import file, parses the items into
        listens, validates them and submits them to the database.

        Args:
            user_id: the user whose listens are to be submitted
            import_task: the import task dict
        """
        user = db_user.get(self.db_conn, user_id)
        if user is None:
            current_app.logger.error("User with id: %s does not exist, skipping import.", user_id)
            return

        import_id = import_task["id"]
        metadata = import_task["metadata"]
        if metadata["status"] in FINISHED_STATUSES:
            # the import is not going to run, its file is of no use to anyone any more
            delete_import_file(import_task["file_path"])
            return

        self.update_import_progress_and_status(import_id, "in_progress", "Importing user listens")

        object_name = import_task["file_path"]
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                # the importers seek around in the uploaded file, so it is downloaded to a
                # temporary file instead of being streamed out of garage
                local_task = dict(import_task, file_path=download_import_file(object_name, tmp_dir))

                validation_stats = self._initialize_validation_stats()
                self.persist_validation_stats(import_id, validation_stats)
                for batch in self.process_import_file(local_task):
                    if self.is_cancelled(import_id):
                        current_app.logger.info("Import %s was cancelled, stopping.", import_id)
                        return
                    validated_listens, validation_stats = self.parse_and_validate_listen_items(
                        batch,
                        validation_stats,
                    )

                    self.submit_listens(validated_listens, user_id, user["musicbrainz_id"], import_id)
                    self.persist_validation_stats(import_id, validation_stats)

            self.update_import_progress_and_status(import_id, "completed", "Import completed!")
            imported = validation_stats["success_count"]
            synapse_client.publish_listens_import(user_id, import_id, import_task["service"], "completed",
                                                  imported=imported,
                                                  skipped=validation_stats["attempted_count"] - imported)
        except Exception as e:
            self.update_import_progress_and_status(import_id, "failed", str(e))
            synapse_client.publish_listens_import(user_id, import_id, import_task["service"], "failed",
                                                  reason=failure_reason(e))
        finally:
            delete_import_file(object_name)

    @abstractmethod
    def process_import_file(self, import_task: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
        """Process the service specific import file.

        Args:
            import_task: the import task dict

        Returns: iterator of batches of raw entries from service import file
        """
        pass

    @abstractmethod
    def parse_listen_batch(self, batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Parse a batch of raw entries into listen format.

        Args:
            batch: a list of raw entries from service import file

        Returns: a list of parsed listens
        """
        pass

    def submit_listens(self, listens: list[dict[str, Any]], user_id: int, username: str, import_id: int) -> None:
        """Submit parsed listens to the database.

        Args:
            listens: a batch of parsed listens
            user_id: the user whose listens are to be submitted
            username: the user's musicbrainz username
            import_id: the import task ID
        """
        if not listens:
            return

        user_metadata = SubmitListenUserMetadata(user_id=user_id, musicbrainz_id=username)
        retries = 10

        while retries >= 0:
            try:
                current_app.logger.debug("Submitting %d listens for user %s", len(listens), username)
                insert_payload(listens, user_metadata, listen_type=LISTEN_TYPE_IMPORT)
                break
            except (InternalServerError, ServiceUnavailable):
                retries -= 1
                current_app.logger.error("ISE while trying to import listens for %s:", username, exc_info=True)
                if retries == 0:
                    self.update_import_progress_and_status(import_id, "failed", "Import failed due to an error")
                    raise ExternalServiceError("ISE while trying to import listens")

    @staticmethod
    def _initialize_validation_stats() -> dict[str, Any]:
        """Return a fresh attempted/success counter dict."""
        return {"attempted_count": 0, "success_count": 0, "detailed_message": ""}

    def parse_and_validate_listen_items(
        self,
        batch: list[dict[str, Any]],
        validation_stats: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Parse raw entries and validate them while updating counters."""
        raw_attempts = len(batch)
        parsed_listens = self.parse_listen_batch(batch)
        parsed_count = len(parsed_listens)
        dropped_during_parsing = raw_attempts - parsed_count

        if dropped_during_parsing > 0:
            current_app.logger.warning(
                "Dropped %d listens during parsing in %s importer", dropped_during_parsing, self.importer_name
            )

        validation_stats["attempted_count"] += raw_attempts

        validated_listens: list[dict[str, Any]] = []
        for listen in parsed_listens:
            try:
                validate_listen(listen, LISTEN_TYPE_IMPORT)
                validated_listens.append(listen)
            except ListenValidationError as e:
                current_app.logger.warning("Invalid listen: %s", e)
        
        validation_stats["success_count"] += len(validated_listens)

        return validated_listens, validation_stats


    def is_cancelled(self, import_id: int) -> bool:
        """ Whether the import was cancelled, e.g. because the user asked to delete their listens.

        Cancelling an import deletes its user_data_import row.
        """
        result = self.db_conn.execute(text("SELECT 1 FROM user_data_import WHERE id = :import_id"), {"import_id": import_id})
        return result.first() is None

    def persist_validation_stats(self, import_id: int, validation_stats: dict[str, Any]) -> None:
        """Persist the current validation counters and message on the import task metadata."""
        detailed_message = self.get_validation_detailed_message() or ""
        update_import_task(
            self.db_conn,
            import_id,
            attempted_count=validation_stats.get("attempted_count", 0),
            success_count=validation_stats.get("success_count", 0),
            detailed_message=detailed_message,
        )

    def get_validation_detailed_message(self) -> str:
        """Get an optional service-specific message to show users in the import summary."""
        return ""

    def update_import_progress_and_status(self, import_id: int, status: str, progress: str) -> None:
        """Update progress for user data import."""
        update_import_task(self.db_conn, import_id, status=status, progress=progress)
