import json
import time
from datetime import datetime, timezone
from random import randint
from unittest.mock import Mock, patch

import amqp
import orjson
import sqlalchemy
from flask import current_app
from kombu.entity import PERSISTENT_DELIVERY_MODE
from redis.exceptions import RedisError

import listenbrainz.db.user as db_user
from listenbrainz.listen import Listen
from listenbrainz.listen_writer.listen_writer import ListenWriterSubscriber
from listenbrainz.listenstore.utils import recalculate_all_user_data
from listenbrainz.rabbitmq import create_rabbitmq_connection
from listenbrainz.tests.integration import NonAPIIntegrationTestCase
from listenbrainz.webserver import redis_connection, listenstore_connection


class ListenWriterTestCase(NonAPIIntegrationTestCase):

    def setUp(self):
        super(ListenWriterTestCase, self).setUp()
        self.ls = listenstore_connection.store
        self.rs = redis_connection._redis

    def send_listen(self, user, filename):
        with open(self.path_to_data_file(filename)) as f:
            payload = json.load(f)
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Token {}'.format(user['auth_token'])},
            content_type='application/json'
        )
        time.sleep(1)  # Wait for the listen writer to process the submission.
        recalculate_all_user_data()
        return response

    def test_dedup(self):
        user = db_user.get_or_create(self.db_conn, 1, 'testlistenwriteruser %d' % randint(1,50000))

        # send the same listen twice
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)

        to_ts = datetime.now(timezone.utc)
        listens = self.ls.fetch_listens(user, to_ts=to_ts)
        self.assertEqual(len(listens), 1)

        recent = self.rs.get_recent_listens(4)
        print(recent)
        self.assertEqual(len(recent), 1)
        self.assertIsInstance(recent[0], Listen)

    def test_update_listen_count_per_day_and_test_timestamps(self):
        """ Tests that listen writer updates the listen count for the
        day in redis for each successful batch written and to see if the user
        timestamps via the listen store are updated in redis.
        """
        user = db_user.get_or_create(self.db_conn, 1, 'testlistenwriteruser %d' % randint(1, 50000))
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)

        self.assertEqual(1, self.rs.get_listen_count_for_day(datetime.now(timezone.utc)))

        (min_ts, max_ts) = self.ls.get_timestamps_for_user(user["id"])
        self.assertEqual(min_ts, datetime.fromtimestamp(1486449409, timezone.utc))
        self.assertEqual(max_ts, datetime.fromtimestamp(1486449409, timezone.utc))

    def test_dedup_user_special_characters(self):

        user = db_user.get_or_create(self.db_conn, 2, 'i have a\\weird\\user, name"\n')

        # send the same listen twice
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)
        to_ts = datetime.now(timezone.utc)
        listens = self.ls.fetch_listens(user, to_ts=to_ts)
        self.assertEqual(len(listens), 1)

    def test_dedup_same_batch(self):

        user = db_user.get_or_create(self.db_conn, 3, 'phifedawg')
        r = self.send_listen(user, 'same_batch_duplicates.json')
        self.assert200(r)

        to_ts = datetime.now(timezone.utc)
        listens = self.ls.fetch_listens(user, to_ts=to_ts)
        self.assertEqual(len(listens), 1)

    def test_dedup_different_users(self):
        """
        Test to make sure listen writer doesn't confuse listens with same timestamps
        but different users to be duplicates
        """

        user1 = db_user.get_or_create(self.db_conn, 1, 'testuser1')
        user2 = db_user.get_or_create(self.db_conn, 2, 'testuser2')

        r = self.send_listen(user1, 'valid_single.json')
        self.assert200(r)
        r = self.send_listen(user2, 'valid_single.json')
        self.assert200(r)

        to_ts = datetime.now(timezone.utc)
        listens = self.ls.fetch_listens(user1, to_ts=to_ts)
        self.assertEqual(len(listens), 1)

        listens = self.ls.fetch_listens(user2, to_ts=to_ts)
        self.assertEqual(len(listens), 1)

    def test_dedup_same_timestamp_different_tracks(self):
        """ Test to check that if there are two tracks w/ the same timestamp,
            they don't get considered as duplicates
        """

        user = db_user.get_or_create(self.db_conn, 1, 'difftracksametsuser')

        # send four different tracks with the same timestamp
        r = self.send_listen(user, 'valid_single.json')
        self.assert200(r)

        r = self.send_listen(user, 'same_timestamp_diff_track_valid_single.json')
        self.assert200(r)

        r = self.send_listen(user, 'same_timestamp_diff_track_valid_single_2.json')
        self.assert200(r)

        r = self.send_listen(user, 'same_timestamp_diff_track_valid_single_3.json')
        self.assert200(r)

        to_ts = datetime.now(timezone.utc)
        listens = self.ls.fetch_listens(user, to_ts=to_ts)
        self.assertEqual(len(listens), 4)

    def test_rejection_queue_on_error(self):
        """ Test that listens are published to rejection queue when processing fails """
        user = db_user.get_or_create(self.db_conn, 1, 'difftracksametsuser')

        connection = create_rabbitmq_connection(current_app.config)

        with connection:
            ts = int(time.time())
            invalid_listen_data = [
                {
                    "user_id": user["id"],
                    "listened_at": ts,
                    "track_metadata": {
                        "artist_name": "\x00Rick Astley",
                        "track_name": "Never Gonna Give You Up",
                    }
                }
            ]

            producer = connection.Producer()
            producer.publish(
                orjson.dumps(invalid_listen_data).decode("utf-8"),
                exchange=current_app.config["INCOMING_EXCHANGE"],
                routing_key="",
                delivery_mode=PERSISTENT_DELIVERY_MODE,
            )

            channel = connection.channel()
            message = None
            for i in range(5):
                time.sleep(0.5)

                try:
                    message = channel.basic_get(current_app.config["REJECTION_QUEUE"], no_ack=True)
                    if message:
                        break
                except amqp.exceptions.NotFound:
                    print("no rejection queue yet, trying again in 0.5 seconds")
                    pass

            self.assertIsNotNone(message, "Expected a message in the rejection queue")

            body = orjson.loads(message.body)
            self.assertIsInstance(body, list)
            self.assertGreater(len(body), 0)

            self.assertEqual(body[0]['user_id'], user["id"])
            self.assertEqual(body[0]['listened_at'], ts)
            listens = self.ls.fetch_listens(user, to_ts=datetime.now(timezone.utc))
            self.assertEqual(len(listens), 0)
            # test listen writer is still working and processing listens
            r = self.send_listen(user, "valid_single.json")
            self.assert200(r)
            listens = self.ls.fetch_listens(user, to_ts=datetime.now(timezone.utc))
            self.assertEqual(len(listens), 1)

    def test_skips_listens_of_paused_and_deleted_users(self):
        active = db_user.get_or_create(self.db_conn, 1, 'activeuser')
        paused = db_user.get_or_create(self.db_conn, 2, 'pauseduser')
        self.db_conn.execute(sqlalchemy.text('UPDATE "user" SET is_paused = true WHERE id = :id'), {"id": paused["id"]})
        self.db_conn.commit()
        deleted_id = paused["id"] + 1000

        writer = ListenWriterSubscriber()

        def saved_user_ids(*user_ids):
            message = Mock(body=orjson.dumps([
                {
                    "user_id": user_id,
                    "user_name": "user",
                    "listened_at": 1486449409,
                    "track_metadata": {"artist_name": "Kanye West", "track_name": "Fade"},
                } for user_id in user_ids
            ]))
            with patch.object(writer, "insert_to_listenstore") as insert:
                writer.callback(message)
            message.ack.assert_called_once()
            return [listen.user_id for listen in insert.call_args.args[0]]

        self.assertEqual(saved_user_ids(active["id"], paused["id"], deleted_id), [active["id"]])

        with patch("listenbrainz.listen_writer.listen_writer.db_user.get",
                   side_effect=sqlalchemy.exc.OperationalError("SELECT", {}, Exception("down"))) as get:
            # users checked before come from the cache
            self.assertEqual(saved_user_ids(active["id"], paused["id"], deleted_id), [active["id"]])
            get.assert_not_called()
            # listens must not be lost when the user cannot be checked
            self.assertEqual(saved_user_ids(deleted_id + 1), [deleted_id + 1])

        with patch("listenbrainz.listen_writer.listen_writer.cache.get", side_effect=RedisError):
            self.assertEqual(saved_user_ids(active["id"]), [active["id"]])
