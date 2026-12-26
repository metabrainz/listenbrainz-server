from abc import ABC
from typing import Union

from flask import current_app

from listenbrainz.domain.external_service import ExternalService, ExternalServiceError
from listenbrainz.db import listens_importer
from listenbrainz.webserver import db_conn


class ImporterService(ExternalService, ABC):
    """ Base class that external music services which also allow to import listen history
    to ListenBrainz should implement."""

    # must exceed the time a worker needs for one claimed batch, or another worker re-claims it mid-batch
    claim_timeout = listens_importer.DEFAULT_CLAIM_TIMEOUT
    # users with no listens for dormant_after are polled as if last updated dormant_delay later; None disables
    dormant_after = None
    dormant_delay = None

    def get_active_users_to_process(self, exclude_error=True) -> list[dict]:
        """ Return list of active users for importing listens. """
        return listens_importer.get_active_users_to_process(db_conn, self.service, exclude_error)

    def claim_users_to_process(self, batch_size=50, exclude_error=True) -> list[dict]:
        """ Claim a batch of users for import processing using SKIP LOCKED. """
        return listens_importer.claim_users_to_process(
            db_conn, self.service, batch_size, exclude_error, self.claim_timeout,
            self.dormant_after, self.dormant_delay
        )

    def release_user_claims(self, user_ids: list[int], touch_last_updated=True):
        """ Release claims for the given users. """
        listens_importer.release_user_claims(db_conn, user_ids, self.service, touch_last_updated)

    def update_status(
        self,
        user_id: int,
        state: str,
        listens_count: int,
        error_message: str = None,
        retry: bool = True,
        error_reason: str = None,
    ):
        """ Update import status for the user.

        Args:
            user_id: the ListenBrainz row ID of the user
            state: import state string (e.g. "Importing", "Synced", "Error")
            listens_count: number of listens imported so far
            error_message: user-friendly error message; if set, stored alongside the status
            retry: whether to retry the import on next run (only relevant when error is set)
            error_reason: stable machine-readable reason for the error
        """
        error = None
        if error_message is not None or error_reason is not None:
            error = {"retry": retry}
            if error_message is not None:
                error["message"] = error_message
            if error_reason is not None:
                error["reason"] = error_reason

        listens_importer.update_status(
            db_conn, user_id, self.service, state, listens_count,
            error=error
        )

    def update_latest_listen_ts(self, user_id: int, timestamp: Union[int, float]):
        """ Update the latest_listened_at field for user with specified ListenBrainz user ID.

        Args:
            user_id: the ListenBrainz row ID of the user
            timestamp: the unix timestamp of the latest listen imported for the user
        """
        listens_importer.update_latest_listened_at(db_conn, user_id, self.service, timestamp)


class ExternalServiceImporterError(ExternalServiceError):
    """ Base exception for all errors raised in the listens importer service."""
    pass
