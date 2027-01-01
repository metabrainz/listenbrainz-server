""" Imports the history of a Last.fm user in chunks, newest first.

The live importer hands a user over here when they are more than backfill_page_threshold pages behind
(a new connection, or a long gap), and carries on polling their new listens. Each task imports at most
CHUNK_PAGES pages and then queues the next chunk, which goes to the back of the queue, so the backfills
of many users take turns instead of one long history holding a worker.
"""
from datetime import timedelta

from flask import current_app

from data.model.external_service import ExternalServiceType
from listenbrainz.background.registry import task
from listenbrainz.db import listens_importer as db_listens_importer
from listenbrainz.domain.external_service import LastfmUserNotRetryableException

CHUNK_PAGES = 5


def _get_importer(service: str):
    # imported here to avoid an import cycle: the live importers import the webserver, which imports the background tasks
    from listenbrainz.listens_importer.lastfm import LastfmImporter
    return {"lastfm": LastfmImporter}[service]()


def backfill_chunk(db_conn, task_row):
    """ Import up to CHUNK_PAGES pages of the chunk's window, newest first, and queue the rest.

    Args:
        task_row: the claimed background_tasks row, whose metadata is the window left to import: service,
            external_service_oauth_id and external_user_id of the connection that queued it, from (unix
            timestamp, included) and to (unix timestamp, exclusive, as in Last.fm)
    """
    user_id = task_row.user_id
    window = dict(task_row.metadata)
    service = ExternalServiceType(window["service"])

    user = db_listens_importer.get_user_for_backfill(db_conn, user_id, service)
    if user is None or user["external_service_oauth_id"] != window["external_service_oauth_id"] \
            or user["external_user_id"] != window["external_user_id"]:
        # re-saving the same Last.fm account keeps the backfill going, its window is still missing;
        # the history of another account is not this user's to import
        current_app.logger.info("User %s disconnected or switched %s account, stopping the backfill.", user_id, service.value)
        return
    if user["is_paused"]:
        # the live importer skips paused users and queues the chunk again once they are unpaused
        db_listens_importer.fail_backfill_chunk(db_conn, task_row, "user is paused")
        current_app.logger.info("User %s is paused, stopping the backfill.", user_id)
        return

    importer = _get_importer(service.value)
    session = importer.make_session()
    imported = 0
    done = False

    try:
        for _ in range(CHUNK_PAGES):
            # always page 1 of a window whose `to` shrinks, so the window alone records progress
            response = importer.get_user_recent_tracks(session, user, 1, from_ts=window["from"], to_ts=window["to"])
            tracks = response["recenttracks"]["track"]
            # a now playing track has no date and is not part of the history
            timestamps = [int(track["date"]["uts"]) for track in tracks if "date" in track]
            if not timestamps:
                done = True
                break

            _, listens, _ = importer.parse_and_validate_listen_items(importer.convert_scrobble_to_listen, tracks)
            if listens:
                # stop before submitting: a queued delete only removes listens submitted before it
                if db_listens_importer.is_delete_pending(db_conn, user_id):
                    current_app.logger.info("A delete is queued for user %s, stopping the backfill.", user_id)
                    return
                importer.submit_listens_to_listenbrainz(user, listens)
                imported += len(listens)

            if int(response["recenttracks"]["@attr"]["totalPages"]) <= 1:
                done = True
                break

            oldest = min(timestamps)
            # `to` is exclusive: oldest + 1 fetches the oldest second again, so scrobbles sharing it on the next
            # page aren't skipped (duplicates are dropped on insert); if a whole page shares it, step past it or
            # the window never shrinks
            window["to"] = oldest + 1 if oldest + 1 < window["to"] else oldest
    except LastfmUserNotRetryableException as e:
        # the user has to act (private profile, account gone), retrying won't help; the failed row keeps
        # the window, which the live importer queues again once it can import the user again
        db_listens_importer.fail_backfill_chunk(db_conn, task_row, str(e))
        importer.service.update_status(user_id, "Error", None, error_message=str(e), retry=False)
        importer.notify_new_error(user, str(e), retry=False)
        current_app.logger.info("Stopping the backfill of user %s: %s", user_id, str(e))
        return

    # any other error propagates and the worker retries the task from the same window; duplicates are dropped on insert
    db_listens_importer.finish_backfill_chunk(db_conn, task_row, service, imported, None if done else window)


# a chunk that keeps failing is marked failed and queued again after the next successful live poll of the user;
# one thread keeps backfills within Last.fm's rate limit alongside the live importer
@task("lastfm_backfill", threads=1, max_attempts=10, timeout=timedelta(minutes=30))
def lastfm_backfill_task(db_conn, listens_conn, task_row):
    backfill_chunk(db_conn, task_row)
