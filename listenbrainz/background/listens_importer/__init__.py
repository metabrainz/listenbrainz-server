from datetime import timedelta

from flask import current_app
from sqlalchemy import text

from listenbrainz import synapse_client
from listenbrainz.background.registry import task
from listenbrainz.background.listens_importer.base import update_import_task
from listenbrainz.background.listens_importer.storage import delete_import_file
from listenbrainz.background.listens_importer.librefm import LibrefmListensImporter
from listenbrainz.background.listens_importer.listenbrainz import ListenBrainzListensImporter
from listenbrainz.background.listens_importer.maloja import MalojaListensImporter
from listenbrainz.background.listens_importer.spotify import SpotifyListensImporter
from listenbrainz.background.listens_importer.panoscrobbler import PanoScrobblerListensImporter
from listenbrainz.background.listens_importer.audioscrobbler import AudioscrobblerListensImporter
from listenbrainz.background.listens_importer.spinitron import SpinitronListensImporter


def import_listens(db_conn, listens_conn, user_id, bg_task_metadata):
    """Main entry point for importing listens."""
    import_id = bg_task_metadata["import_id"]

    result = db_conn.execute(text("""
      SELECT *
        FROM user_data_import
       WHERE id = :import_id
    """), {"import_id": import_id})

    import_task = result.mappings().first()
    if import_task is None:
        current_app.logger.error("No import with import_id: %s, skipping.", import_id)
        return

    import_task = dict(import_task)
    service = import_task["service"]
    if service == "spotify":
        importer = SpotifyListensImporter(db_conn, listens_conn)
    elif service == "listenbrainz":
        importer = ListenBrainzListensImporter(db_conn, listens_conn)
    elif service == "librefm":
        importer = LibrefmListensImporter(db_conn, listens_conn)
    elif service == "panoscrobbler":
        importer = PanoScrobblerListensImporter(db_conn, listens_conn)
    elif service == "maloja":
        importer = MalojaListensImporter(db_conn, listens_conn)
    elif service == "audioscrobbler":
        importer = AudioscrobblerListensImporter(db_conn, listens_conn)
    elif service == "spinitron":
        importer = SpinitronListensImporter(db_conn, listens_conn)
    else:
        msg = f"Unsupported service: {service}"
        update_import_task(db_conn, import_id, status="failed", progress=msg)
        synapse_client.publish_listens_import(user_id, import_id, service, "failed", reason="unsupported_service")
        raise ValueError(msg)
    importer.import_listens(user_id, import_task)


def import_failed(db_conn, task_row):
    import_id = task_row.metadata["import_id"]
    row = db_conn.execute(
        text("SELECT file_path, service, metadata->>'status' AS status FROM user_data_import WHERE id = :import_id"),
        {"import_id": import_id},
    ).first()
    # The user cancelled the import and its row was deleted, so don't notify them.
    if row is None:
        return
    # The listens were all imported and the user was told, so a later failure doesn't undo that.
    if row.status == "completed":
        return
    update_import_task(db_conn, import_id, status="failed", progress="Import failed, please try again.")
    # If the import marked itself failed, the user was already notified. Only notify them here if the worker died.
    if row.status != "failed":
        synapse_client.publish_listens_import(task_row.user_id, import_id, row.service, "failed",
                                              reason="internal_error")
    if row.file_path:
        delete_import_file(row.file_path)


@task("import_listens", threads=2, max_attempts=3, timeout=timedelta(hours=6), on_failed=import_failed)
def import_listens_task(db_conn, listens_conn, task_row):
    import_listens(db_conn, listens_conn, task_row.user_id, task_row.metadata)
