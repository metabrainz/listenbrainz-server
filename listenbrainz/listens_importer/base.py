import abc
import signal
import time
from abc import abstractmethod
from datetime import datetime, timezone

from brainzutils import metrics
from flask import current_app, render_template
from psycopg2 import DatabaseError
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import InternalServerError, ServiceUnavailable

from brainzutils.mail import send_mail

from listenbrainz.db.exceptions import DatabaseException
from listenbrainz.domain.external_service import ExternalServiceError, ListensImporterUserError
from listenbrainz.webserver.errors import ListenValidationError
from listenbrainz.webserver.models import SubmitListenUserMetadata
from listenbrainz.webserver.views.api_tools import LISTEN_TYPE_IMPORT, insert_payload, validate_listen, \
    LISTEN_TYPE_SINGLE, LISTEN_TYPE_PLAYING_NOW

from listenbrainz.db import user as db_user
from listenbrainz import synapse_client
import listenbrainz

METRIC_UPDATE_INTERVAL = 60  # seconds
BATCH_SIZE = 50


class ListensImporter(abc.ABC):

    # If True, users with a retryable error are imported again on the next run.
    # If False, any error stops the import until the user reconnects.
    retries_errors = False

    def __init__(self, name, user_friendly_name, service):
        self.name = name
        self.user_friendly_name = user_friendly_name
        self.service = service
        # number of listens imported since last metric update was submitted
        self._listens_imported_since_last_update = 0
        self._metric_submission_time = time.monotonic() + METRIC_UPDATE_INTERVAL
        self.exclude_error = True
        self._pending_claim_user_ids = set()
        self._shutdown_requested = False

    def notify_error(self, musicbrainz_id: str, error: str):
        """ Notifies specified user via email about error during Spotify import.

        Args:
            musicbrainz_id: the MusicBrainz ID of the user
            error: a description of the error encountered.
        """
        user_email = db_user.get_by_mb_id(listenbrainz.webserver.db_conn, musicbrainz_id, fetch_email=True)["email"]
        if not user_email:
            return

        link = current_app.config['SERVER_ROOT_URL'] + '/settings/music-services/details/'
        text = render_template(
            'emails/listens_importer_error.txt',
            error=error,
            link=link,
            service=self.user_friendly_name,
        )
        send_mail(
            subject=f'ListenBrainz {self.user_friendly_name} Importer Error',
            text=text,
            recipients=[user_email],
            from_name='ListenBrainz',
            from_addr='noreply@' + current_app.config['MAIL_FROM_DOMAIN'],
        )

    def record_error(self, user: dict, listens_count: int, error: str, *, retry: bool, reason: str,
                     error_reason: str = None):
        """ Save the error in the user's import status, and notify the user if the error is new.

        Args:
            user: the claimed user; user['error'] is the error stored before this attempt
            listens_count: the number of listens imported so far
            error: a description of the error
            retry: whether to try the import again on the next run
            reason: reason code for the notification, e.g. token_revoked
            error_reason: reason code stored in the import status. See ImporterService.update_status.
        """
        previous = user.get('error')
        # Keep the time of the first error since the import last worked, so repeats don't notify the user again.
        since = (previous or {}).get('since') or int(time.time())
        self.service.update_status(user['user_id'], "Error", listens_count, error_message=error, retry=retry,
                                   error_reason=error_reason, error_since=since)
        self.notify_new_error(user, error, retry, reason, since)

    def notify_new_error(self, user: dict, error: str, retry: bool, reason: str, since: int):
        """ Notify the user when their import fails, but not again on every retry.

        Args:
            user: the claimed user; user['error'] is the error stored before this attempt
            error: a description of the new error
            retry: whether the new error will be retried
            reason: reason code for the new error
            since: unix time of the first error since the import last worked

        The user is emailed if they had no error before, or if a retryable error has
        become one they must fix, e.g. by turning off privacy mode on Last.fm. Only errors
        the user must fix go to the bell: we retry the others on our own.
        """
        previous = user.get('error')
        if previous is not None and not (previous.get('retry', True) and not retry):
            return
        if not (retry and self.retries_errors):
            synapse_client.publish_sync_error(user, self.service.service.value, reason, since)
        if current_app.config['TESTING']:
            return
        self.notify_error(user['musicbrainz_id'], error)

    def parse_and_validate_listen_items(self, converter, items):
        """ Converts and validates the listens received from the external service API.

        Args:
            converter: a function to parse the incoming items that returns a tuple of (listen, listen_type)
            items: a list of listen events received from the external

        Returns:
            tuple of (now playing listen, a list of recent listens to submit to ListenBrainz, timestamp of latest listen)
        """
        now_playing_listen = None
        listens = []
        latest_listen_ts = None

        for item in items:
            listen, listen_type = converter(item)

            if listen_type == LISTEN_TYPE_IMPORT and \
                    (latest_listen_ts is None or listen['listened_at'] > latest_listen_ts):
                latest_listen_ts = listen['listened_at']

            try:
                validate_listen(listen, listen_type)
                if listen_type == LISTEN_TYPE_IMPORT or listen_type == LISTEN_TYPE_SINGLE:
                    listens.append(listen)

                # set the first now playing listen to now_playing and ignore the rest
                if listen_type == LISTEN_TYPE_PLAYING_NOW and now_playing_listen is None:
                    now_playing_listen = listen
            except ListenValidationError:
                pass
        return now_playing_listen, listens, latest_listen_ts

    def submit_listens_to_listenbrainz(self, user: dict, listens: list[dict], listen_type=LISTEN_TYPE_IMPORT):
        """ Submit a batch of listens to ListenBrainz

        Args:
            user: the user whose listens are to be submitted, dict should contain
                at least musicbrainz_id and user_id
            listens: a list of listens to be submitted
            listen_type: the type of listen (single, import, playing_now)
        """
        username = user['musicbrainz_id']
        user_metadata = SubmitListenUserMetadata(user_id=user['user_id'], musicbrainz_id=username)
        retries = 10
        while retries >= 0:
            try:
                current_app.logger.debug('Submitting %d listens for user %s', len(listens), username)
                insert_payload(listens, user_metadata, listen_type=listen_type)
                current_app.logger.debug('Submitted!')
                break
            except (InternalServerError, ServiceUnavailable) as e:
                retries -= 1
                current_app.logger.error('ISE while trying to import listens for %s: %s', username, str(e))
                if retries == 0:
                    raise ExternalServiceError('ISE while trying to import listens: %s', str(e))

    @abstractmethod
    def process_one_user(self, user):
        pass

    def process_all_users(self):
        """ Claim a batch of users and import their listens.

        Uses claim-based work distribution so multiple workers can run
        safely in parallel without processing the same users.

        Returns:
            (success, failure) where
                success: the number of users whose plays were successfully imported.
                failure: the number of users for whom we faced errors while importing.
        """
        try:
            users = self.service.claim_users_to_process(batch_size=BATCH_SIZE, exclude_error=self.exclude_error)
        except DatabaseException as e:
            listenbrainz.webserver.db_conn.rollback()
            current_app.logger.error('Cannot get list of users due to error %s', str(e), exc_info=True)
            return 0, 0

        if not users:
            return 0, 0

        # users are claimed oldest last_updated first, so this shows how far behind the importer is;
        # batches with errored users are left out, their last_updated is as old as their first error
        stalest = min((user['last_updated'] for user in users if user['last_updated']), default=None)
        if stalest and self.exclude_error:
            metrics.set(self.name, stalest_user_age=(datetime.now(timezone.utc) - stalest).total_seconds())

        current_app.logger.info('Process %d users...' % len(users))
        success = 0
        failure = 0
        self._pending_claim_user_ids = {user['user_id'] for user in users}
        try:
            for user in users:
                if self._shutdown_requested:
                    break

                try:
                    self._listens_imported_since_last_update += self.process_one_user(user)
                    success += 1
                except ListensImporterUserError:
                    current_app.logger.info(
                        f"{self.name} could not import listens for user %s:",
                        user['musicbrainz_id'],
                        exc_info=True
                    )
                    failure += 1
                except (DatabaseException, DatabaseError, SQLAlchemyError):
                    listenbrainz.webserver.db_conn.rollback()
                    current_app.logger.error(f'{self.name} could not import listens for user %s:',
                                             user['musicbrainz_id'], exc_info=True)
                    failure += 1
                except Exception:
                    current_app.logger.error(f'{self.name} could not import listens for user %s:',
                                             user['musicbrainz_id'], exc_info=True)
                    failure += 1
                finally:
                    # skip if the shutdown handler already released it, another worker may own it now
                    if user['user_id'] in self._pending_claim_user_ids:
                        self.service.release_user_claims([user['user_id']])
                        self._pending_claim_user_ids.discard(user['user_id'])

                if time.monotonic() > self._metric_submission_time:
                    self._metric_submission_time += METRIC_UPDATE_INTERVAL
                    metrics.set(self.name, imported_listens=self._listens_imported_since_last_update)
                    self._listens_imported_since_last_update = 0
        finally:
            if self._pending_claim_user_ids:
                self.service.release_user_claims(list(self._pending_claim_user_ids), touch_last_updated=False)
                self._pending_claim_user_ids = set()

        current_app.logger.info('Processed %d users successfully!', success)
        current_app.logger.info('Encountered errors while processing %d users.', failure)
        return success, failure

    def _release_on_shutdown(self, signum, frame):
        """ Best-effort release of all claims in the current batch on SIGTERM.

        The currently-processing user is released too: the supervisor will likely
        SIGKILL us before a long import finishes, which would otherwise leave that
        user claimed until the timeout. If another worker picks it up meanwhile,
        the duplicate listens are dropped on insert (ON CONFLICT DO NOTHING).
        """

        ids_to_release = self._pending_claim_user_ids.copy()
        if ids_to_release:
            try:
                self.service.release_user_claims(list(ids_to_release), touch_last_updated=False)
                self._pending_claim_user_ids -= ids_to_release
                current_app.logger.info(
                    'Released %d pending user claims on shutdown.',
                    len(ids_to_release),
                )
            except Exception:
                current_app.logger.error('Failed to release claims on shutdown:', exc_info=True)
        self._shutdown_requested = True

    def main(self):
        current_app.logger.info(f'{self.name} started...')
        signal.signal(signal.SIGTERM, self._release_on_shutdown)
        while not self._shutdown_requested:
            t = time.monotonic()
            success, failure = self.process_all_users()
            total_users = success + failure
            if total_users > 0:
                total_time = time.monotonic() - t
                avg_time = total_time / total_users
                metrics.set(self.name,
                            users_processed=total_users,
                            time_to_process_all_users=total_time,
                            time_to_process_one_user=avg_time)
                current_app.logger.info('All %d users in batch have been processed.', total_users)
                current_app.logger.info('Total time taken: %.2f s, average time per user: %.2f s.', total_time,
                                        avg_time)
            # every connected user is claimable, so with more users than a batch this never pauses and the
            # provider's rate limit is the only throttle; the pause keeps a few users from being polled back to back
            if total_users < BATCH_SIZE:
                time.sleep(10)
