import json
import time
from datetime import datetime, timezone
from unittest import mock

from brainzutils import cache
from sqlalchemy import text

import listenbrainz.db.user as db_user
from listenbrainz.db import listens as listens_db
from listenbrainz.background.delete import delete_listens_history
from listenbrainz.listenstore.timescale_listenstore import REDIS_USER_LISTEN_COUNT
from listenbrainz.listenstore.timescale_utils import recalculate_all_user_data
from listenbrainz.tests.integration import IntegrationTestCase
from listenbrainz.webserver import db_conn


class SettingsViewsTestCase(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.user = db_user.get_or_create(self.db_conn, 1, 'iliekcomputers')
        db_user.agree_to_gdpr(self.db_conn, self.user['musicbrainz_id'])
        self.redis = cache._r

    def tearDown(self):
        with self.app.app_context():
            self.redis.flushall()
        super(SettingsViewsTestCase, self).tearDown()

    def send_listens(self):
        with open(self.path_to_data_file('user_export_test.json')) as f:
            payload = json.load(f)
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen'),
            data=json.dumps(payload),
            headers={'Authorization': 'Token {}'.format(self.user['auth_token'])},
            content_type='application/json'
        )
        time.sleep(1)
        recalculate_all_user_data()
        return response

    def test_user_page_latest_listen(self):
        resp = self.send_listens()
        self.assert200(resp)

        r = self.client.post(self.custom_url_for('user.profile', path="", user_name=self.user['musicbrainz_id']))
        self.assert200(r)
        json_response = r.json
        self.assertEqual(json_response['latestListenTs'], 1618500200)

    def test_delete_listens(self):
        """ Asking to delete listens queues a delete_listens background task. """
        self.temporary_login(self.user['login_id'])
        resp = self.client.get(self.custom_url_for('settings.index', path='delete-listens'))
        self.assert200(resp)

        with mock.patch("listenbrainz.webserver.views.settings.add_task") as add_task:
            resp = self.client.post(self.custom_url_for('settings.delete_listens'))
        self.assertEqual(resp.status_code, 200)
        add_task.assert_called_once_with(self.user["id"], "delete_listens")

    def test_delete_listens_history(self):
        """ The delete_listens task removes the user's listens and resets their listen count and latest import. """
        # send three listens for the user
        resp = self.send_listens()
        self.assert200(resp)

        # set the latest_import ts to a non-default value, so that we can check it was
        # reset later
        val = int(time.time())
        resp = self.client.post(
            self.custom_url_for('api_v1.latest_import'),
            data=json.dumps({'ts': val}),
            headers={'Authorization': 'Token {}'.format(self.user['auth_token'])},
            content_type='application/json',
        )
        self.assert200(resp)
        resp = self.client.get(self.custom_url_for('api_v1.latest_import', user_name=self.user['musicbrainz_id']))
        self.assert200(resp)
        self.assertEqual(resp.json['latest_import'], val)

        self.assertNotEqual(self.redis.ttl(cache._prep_key(REDIS_USER_LISTEN_COUNT + str(self.user['id']))), 0)

        # check that listens have been successfully submitted
        resp = self.client.get(self.custom_url_for('api_v1.get_listen_count', user_name=self.user['musicbrainz_id']))
        self.assert200(resp)
        self.assertEqual(json.loads(resp.data)['payload']['count'], 3)

        # what the delete_listens background task runs
        with self.app.app_context():
            delete_listens_history(db_conn, self.user["id"], datetime.now(timezone.utc))

        with listens_db.engine.connect() as connection:
            remaining = connection.execute(text(
                "SELECT count(*) FROM listen WHERE user_id = :user_id"
            ), {"user_id": self.user["id"]}).scalar()
            history_count = connection.execute(text(
                "SELECT count(*) FROM deleted_user_listen_history WHERE user_id = :user_id"
            ), {"user_id": self.user["id"]}).scalar()

        self.assertEqual(remaining, 0)
        self.assertGreater(history_count, 0)
        resp = self.client.get(self.custom_url_for(
            'api_v1.get_listen_count', user_name=self.user['musicbrainz_id']
        ))
        self.assert200(resp)
        self.assertEqual(json.loads(resp.data)['payload']['count'], 0)

        # check that the latest_import timestamp has been reset too
        resp = self.client.get(self.custom_url_for('api_v1.latest_import', user_name=self.user['musicbrainz_id']))
        self.assert200(resp)
        self.assertEqual(resp.json['latest_import'], 0)
