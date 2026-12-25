#!/usr/bin/env python3
import time
from datetime import datetime
from time import monotonic

import psycopg2
import sqlalchemy.exc
import orjson
import sqlalchemy
from brainzutils import cache, metrics
from flask import current_app
from kombu import Exchange, Queue, Consumer, Message
from kombu.entity import PERSISTENT_DELIVERY_MODE
from kombu.mixins import ConsumerProducerMixin
from more_itertools import chunked
from redis.exceptions import RedisError

import listenbrainz.db.user as db_user
from listenbrainz import db, messybrainz
from listenbrainz.listen import Listen
from listenbrainz.rabbitmq import create_rabbitmq_connection, get_incoming_exchange, get_incoming_queue
from listenbrainz.webserver import create_app, redis_connection, listenstore_connection
from listenbrainz.webserver.listens_cache import invalidate_user_listen_caches
from listenbrainz.webserver.views.api_tools import MAX_ITEMS_PER_MESSYBRAINZ_LOOKUP

METRIC_UPDATE_INTERVAL = 60  # seconds
USER_ACTIVE_CACHE_KEY = "listen_writer_user_active:%d"
USER_ACTIVE_CACHE_TTL = 60  # seconds


class ListenWriterSubscriber(ConsumerProducerMixin):

    def __init__(self):
        self.connection = None

        self.incoming_exchange = get_incoming_exchange(current_app.config)
        self.incoming_queue = get_incoming_queue(current_app.config)
        self.rejection_exchange = Exchange(current_app.config["REJECTION_EXCHANGE"], "fanout", durable=True)
        self.rejection_queue = Queue(current_app.config["REJECTION_QUEUE"], exchange=self.rejection_exchange, durable=True)

        self.ERROR_RETRY_DELAY = 3  # number of seconds to wait until retrying an operation

        # these are counts since the last metric update was submitted
        self.incoming_listens = 0
        self.unique_listens = 0
        self.metric_submission_time = monotonic() + METRIC_UPDATE_INTERVAL

    def get_consumers(self, _, channel):
        return [
            Consumer(
                channel,
                queues=[self.incoming_queue],
                on_message=lambda x: self.callback(x),
                prefetch_count=500
            )
        ]

    def callback(self, message: Message):
        """ Process a message from the incoming queue.

            Listens of paused and deleted users are dropped, they can be in the queue from before that.

            1. Commit each new listen with its outbox event, then ack the incoming message.
            2. If a listen fails to insert, send it to the rejection queue. Ack the incoming message. If
               adding the message to the rejection queue fails, bubble up the error to cause a service
               restart.
            3. If a listen fails to insert due to a database error, sleep for a few seconds and bubble up
               the error to cause a service restart.
        """
        try:
            listens = self.skip_inactive_users(orjson.loads(message.body))

            msb_listens = []
            for chunk in chunked(listens, MAX_ITEMS_PER_MESSYBRAINZ_LOOKUP):
                msb_listens.extend(self.messybrainz_lookup(chunk))

            submit = [Listen.from_json(listen) for listen in msb_listens]
            self.insert_to_listenstore(submit)
        except (psycopg2.OperationalError, sqlalchemy.exc.OperationalError):
            current_app.logger.error("Error processing listens due to database issues:", exc_info=True)
            time.sleep(self.ERROR_RETRY_DELAY)
            raise
        except Exception:
            current_app.logger.error("Error processing listens, publishing to rejection queue:", exc_info=True)
            try:
                self.producer.publish(
                    exchange=self.rejection_exchange,
                    routing_key="",
                    body=message.body,
                    delivery_mode=PERSISTENT_DELIVERY_MODE,
                    declare=[self.rejection_exchange, self.rejection_queue]
                )
            except Exception:
                current_app.logger.error("Failed to publish to rejection queue:", exc_info=True)
                time.sleep(self.ERROR_RETRY_DELAY)
                raise

        message.ack()

    def skip_inactive_users(self, listens):
        """ Return the listens without those of paused and deleted users. """
        active = {user_id for user_id in {listen["user_id"] for listen in listens} if self.is_user_active(user_id)}
        return [listen for listen in listens if listen["user_id"] in active]

    def is_user_active(self, user_id):
        """ Check that the user exists and is not paused. If that cannot be checked, the user counts as active
            because skipped listens are lost.
        """
        try:
            key = USER_ACTIVE_CACHE_KEY % user_id
            active = cache.get(key)
            if active is None:
                with db.engine.connect() as conn:
                    user = db_user.get(conn, user_id)
                active = user is not None and not user["is_paused"]
                cache.set(key, active, USER_ACTIVE_CACHE_TTL)
                if not active:
                    current_app.logger.warning("Skipping listens of paused or deleted user %s", user_id)
            return active
        except (sqlalchemy.exc.SQLAlchemyError, RedisError):
            current_app.logger.error("Unable to check user %s, saving their listens:", user_id, exc_info=True)
            return True

    def messybrainz_lookup(self, listens):
        msb_listens = []
        for listen in listens:
            if 'additional_info' not in listen['track_metadata']:
                listen['track_metadata']['additional_info'] = {}

            data = {
                'artist': listen['track_metadata']['artist_name'],
                'title': listen['track_metadata']['track_name'],
                'release': listen['track_metadata'].get('release_name'),
            }
            track_number = listen['track_metadata']['additional_info'].get('track_number')
            if track_number:
                data['track_number'] = str(track_number)

            duration = listen['track_metadata']['additional_info'].get('duration')
            if duration:
                data['duration'] = duration * 1000  # convert into ms
            else:  # try duration_ms field next
                duration_ms = listen['track_metadata']['additional_info'].get('duration_ms')
                if duration_ms:
                    data['duration'] = duration_ms

            msb_listens.append(data)

        msb_responses = messybrainz.submit_listens_and_sing_me_a_sweet_song(msb_listens)

        augmented_listens = []
        for listen, msid in zip(listens, msb_responses):
            listen['recording_msid'] = msid
            augmented_listens.append(listen)
        return augmented_listens

    def insert_to_listenstore(self, data):
        """Persist listens and their events, then update best-effort Redis state."""
        if not data:
            return 0

        self.incoming_listens += len(data)

        rows_inserted = listenstore_connection.store.insert(data)
        if not rows_inserted:
            return len(data)

        try:
            redis_connection._redis.increment_listen_count_for_day(day=datetime.today(), count=len(rows_inserted))
        except Exception:
            # Not critical, so if this errors out, just log it to Sentry and move forward
            current_app.logger.error("Could not update listen count per day in redis", exc_info=True)

        unique = []
        inserted_keys = set(rows_inserted)
        for listen in data:
            key = (listen.timestamp, listen.user_id, str(listen.recording_msid))
            if key in inserted_keys:
                unique.append(listen)
                inserted_keys.remove(key)

        try:
            for user_id in {row[1] for row in rows_inserted}:
                invalidate_user_listen_caches(user_id)
        except Exception:
            current_app.logger.error("Unable to invalidate listen cache", exc_info=True)

        try:
            redis_connection._redis.update_recent_listens(unique)
        except Exception:
            current_app.logger.error("Unable to update recent listens", exc_info=True)
        self.unique_listens += len(rows_inserted)

        if monotonic() > self.metric_submission_time:
            self.metric_submission_time += METRIC_UPDATE_INTERVAL
            timestamp = time.time_ns()
            # Keep existing dashboards current while they migrate to the listen_writer measurement.
            for measurement in ("listen_writer", "timescale_writer"):
                metrics.set(measurement, timestamp=timestamp,
                            incoming_listens=self.incoming_listens, unique_listens=self.unique_listens)
            self.incoming_listens = 0
            self.unique_listens = 0

        return len(data)

    def init_rabbitmq_connection(self):
        self.connection = create_rabbitmq_connection(current_app.config)

    def start(self):
        while True:
            try:
                current_app.logger.info("Listen Writer started.")
                self.init_rabbitmq_connection()
                self.run()
            except KeyboardInterrupt:
                current_app.logger.error("Keyboard interrupt!")
                break
            except Exception:
                current_app.logger.error("Error in Listen Writer:", exc_info=True)
                current_app.logger.error("Sleeping 3 seconds and exiting...", exc_info=True)
                time.sleep(self.ERROR_RETRY_DELAY)
                break


if __name__ == "__main__":
    # The consul sizes are per uwsgi worker and bypass_pgbouncer makes them direct backends.
    # This consumer is single threaded, only uses db to check users and never touches meb, so one
    # connection each.
    app = create_app(
        bypass_pgbouncer=True,
        use_pool=True,
        pool_size_overrides={
            "db": (1, 1),
            "listens": (1, 1),
            "meb": (1, 1),
        },
    )
    with app.app_context():
        rc = ListenWriterSubscriber()
        rc.start()
