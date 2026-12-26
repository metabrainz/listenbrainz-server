"""Relay committed listen and delete events to RabbitMQ with publisher confirms."""
import time

import orjson
from kombu import Queue
from more_itertools import chunked
from sqlalchemy import text

from listenbrainz.clickhouse.ingestion.queues import delete_queue, mapper_queue, publish_confirmed
from listenbrainz.db import listens as listens_db
from listenbrainz.rabbitmq import create_rabbitmq_connection
from listenbrainz.utils import ProgressLog
from listenbrainz.webserver import create_app
from listenbrainz.webserver.views.api_tools import MAX_LISTENS_PER_RMQ_MESSAGE

BATCH_SIZE = 250
# The submission API caps average size per listen. One stored row can be much
# larger, so avoid eagerly decoding a whole relay or reconciliation page.
PAYLOAD_FETCH_SIZE = 8
RETENTION_DAYS = 7


def publish_rows(producer, target, rows, *, declare=(), direct_to_queue=False):
    """Publish batches of outbox events and return their confirmed IDs."""
    events = (
        dict(row.payload, kind=row.kind, schema_version=1, event_id=row.id)
        for row in rows
    )
    ids = []
    for batch in chunked(events, MAX_LISTENS_PER_RMQ_MESSAGE):
        publish_confirmed(producer, target, orjson.dumps(batch), declare=declare, direct_to_queue=direct_to_queue)
        ids.extend(event["event_id"] for event in batch)
    return ids


def relay_batch(engine, producer, config, *, deletes=False):
    """Publish and mark one batch. A crash after a confirm can repeat its stable event IDs."""
    predicate = "kind <> 'insert'" if deletes else "kind = 'insert'"
    target = delete_queue(config) if deletes else mapper_queue(config)
    declare = () if deletes else (Queue(config["UNIQUE_QUEUE"], exchange=target.exchange, durable=True),)
    with engine.begin() as connection:
        statement = text(f"""
            SELECT id, kind, payload FROM listen_event_outbox
             WHERE published_at IS NULL AND {predicate}
             ORDER BY id LIMIT :limit FOR UPDATE SKIP LOCKED
        """).execution_options(yield_per=PAYLOAD_FETCH_SIZE)
        with connection.execute(statement, {"limit": BATCH_SIZE}) as rows:
            sent = publish_rows(producer, target, rows, declare=declare)
        if sent:
            connection.execute(text("""
                UPDATE listen_event_outbox SET published_at = clock_timestamp() WHERE id = ANY(:ids)
            """), {"ids": sent})
    return len(sent)


def expire_published(engine):
    """Prune a bounded number of confirmed rows. Pending rows never expire."""
    with engine.begin() as connection:
        return connection.execute(text("""
            DELETE FROM listen_event_outbox WHERE id IN (
                SELECT id FROM listen_event_outbox
                 WHERE published_at < now() - (:days * interval '1 day')
                 ORDER BY published_at LIMIT :limit FOR UPDATE SKIP LOCKED
            )
        """), {"days": RETENTION_DAYS, "limit": BATCH_SIZE * 10}).rowcount


def run_relay(app):
    next_cleanup = 0
    deletes_first = True
    progress = ProgressLog(app.logger, "Listen outbox relay", ("listens", "deletions", "expired"))
    with app.app_context():
        app.logger.info("Listen outbox relay starting")
        while True:
            try:
                with create_rabbitmq_connection(
                    app.config, transport_options={"confirm_publish": True}
                ) as connection, connection.Producer() as producer:
                    app.logger.info("Listen outbox relay connected to RabbitMQ")
                    while True:
                        sent = 0
                        for deletes in (deletes_first, not deletes_first):
                            # On reconnect, give the other queue the next attempt.
                            deletes_first = not deletes
                            batch = relay_batch(listens_db.engine, producer, app.config, deletes=deletes)
                            progress.add(**{"deletions" if deletes else "listens": batch})
                            sent += batch
                            if time.monotonic() >= next_cleanup:
                                removed = expire_published(listens_db.engine)
                                progress.add(expired=removed)
                                # Catch up immediately after long outages.
                                next_cleanup = time.monotonic() + (0 if removed == BATCH_SIZE * 10 else 10)
                        progress.maybe_log()
                        if not sent:
                            time.sleep(0.25)
            except Exception:
                app.logger.exception("Listen outbox relay failed, retrying")
                time.sleep(2)


def main():
    app = create_app(use_pool=True, pool_size_overrides={"db": (1, 1), "listens": (1, 1), "meb": (1, 1)})
    run_relay(app)


if __name__ == "__main__":
    main()
