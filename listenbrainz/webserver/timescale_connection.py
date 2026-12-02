import time
from typing import Optional

from listenbrainz.db import listens as listens_db
from listenbrainz.listenstore import PostgresListenStore

_ts: Optional[PostgresListenStore] = None


def init_timescale_connection(app):
    global _ts

    # LISTENSTORE_UP takes the listenstore offline for maintenance, the decorators in
    # listenbrainz.webserver.decorators then turn requests that need it away
    if not app.config["LISTENSTORE_UP"]:
        app.logger.warning("Not creating PostgresListenStore instance, the listenstore is marked down")
        return

    if not listens_db.engine:
        app.logger.error("Cannot create PostgresListenStore instance, listens database engine not initialized")
        return

    while True:
        try:
            _ts = PostgresListenStore(app.logger)
            break
        except Exception:
            app.logger.error(f"Couldn't create PostgresListenStore instance (sleeping and trying again...):", exc_info=True)
            time.sleep(2)

    return _ts
