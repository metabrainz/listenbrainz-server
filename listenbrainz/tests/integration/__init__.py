import json
import time

import listenbrainz.db.user as db_user
from flask import current_app, url_for

from redis import Redis

from listenbrainz.webserver.testing import ServerTestCase, APICompatServerTestCase
from listenbrainz.db.testing import DatabaseTestCase, TimescaleTestCase
from listenbrainz.background.background_tasks import BackgroundTasks, claim_task
from listenbrainz.background.registry import TASKS


class IntegrationTestCase(ServerTestCase, DatabaseTestCase):

    @classmethod
    def setUpClass(cls):
        ServerTestCase.setUpClass()
        DatabaseTestCase.setUpClass()

    def setUp(self):
        ServerTestCase.setUp(self)
        DatabaseTestCase.setUp(self)

    def tearDown(self):
        with self.app.app_context():
            r = Redis(host=current_app.config['REDIS_HOST'], port=current_app.config['REDIS_PORT'])
            r.flushall()
        ServerTestCase.tearDown(self)
        DatabaseTestCase.tearDown(self)

    @classmethod
    def tearDownClass(cls):
        ServerTestCase.tearDownClass()
        DatabaseTestCase.tearDownClass()

    def run_background_tasks(self):
        """ Run every due background task in this process, as the worker would.

        The test environment runs no background worker, so a test that needs its tasks processed calls this.
        """
        worker = BackgroundTasks()
        with self.app.app_context():
            while claimed := [(task, task_type) for task_type in TASKS.values()
                              if (task := claim_task(task_type)) is not None]:
                for task, task_type in claimed:
                    worker.run_task(task, task_type)


class NonAPIIntegrationTestCase(IntegrationTestCase, TimescaleTestCase):
    """ Integration test class for non-api services that require app context.
    Avoid using this for testing API endpoints. """

    @classmethod
    def setUpClass(cls):
        IntegrationTestCase.setUpClass()
        TimescaleTestCase.setUpClass()

    def setUp(self):
        IntegrationTestCase.setUp(self)
        TimescaleTestCase.setUp(self)
        self.ctx = self.app.test_request_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()
        IntegrationTestCase.tearDown(self)
        TimescaleTestCase.tearDown(self)

    @classmethod
    def tearDownClass(cls):
        IntegrationTestCase.tearDownClass()
        TimescaleTestCase.tearDownClass()


class ListenAPIIntegrationTestCase(IntegrationTestCase, TimescaleTestCase):
    def setUp(self):
        IntegrationTestCase.setUp(self)
        TimescaleTestCase.setUp(self)
        self.user = db_user.get_or_create(self.db_conn, 1, 'testuserpleaseignore')
        db_user.agree_to_gdpr(self.db_conn, self.user['musicbrainz_id'])
        self.user2 = db_user.get_or_create(self.db_conn, 2, 'all_muppets_all_of_them')

    def tearDown(self):
        IntegrationTestCase.tearDown(self)
        TimescaleTestCase.tearDown(self)

    def wait_for_query_to_have_items(self, url, num_items, attempts=10, **kwargs):
        """Try the provided query in a loop until the required number of returned listens is available.
        In integration tests, we send data through a number of services before it hits the database,
        so we often have to wait. In some cases this takes longer than others, so we loop a few
        times until we have the correct number of items.

        Arguments:
            url: the url to GET
            num_items: The number of listens expected to be in the response
            kwargs: any additional arguments to pass to the client GET

        Returns the result from a flask client GET
        """
        # listens can come from a background task, such as an import, which no worker runs in tests
        self.run_background_tasks()
        count = 0
        while count < attempts:
            count += 1

            response = self.client.get(url, **kwargs)
            data = json.loads(response.data)['payload']
            if data['count'] == num_items:
                return response
            time.sleep(0.5)

        self.fail(f"Expected {num_items} listens from {url} after {attempts} attempts; "
                  f"last response: {response.get_data(as_text=True)}")

    def send_data(self, payload, user=None, wait_for_writer=False, url_params={}):
        """ Sends payload to api.submit_listen and return the response
        """
        if not user:
            user = self.user
        response = self.client.post(
            self.custom_url_for('api_v1.submit_listen', **url_params),
            data=json.dumps(payload),
            headers={'Authorization': 'Token {}'.format(user['auth_token'])},
            content_type='application/json'
        )
        if wait_for_writer:
            # wait only if asked because there are many tests for invalid
            # submissions or where we don't fetch listens. in those cases, this
            # sleep will add unnecessary slowness. listen counts are updated at
            # ingest, so no recalculation is needed.
            time.sleep(0.5)  # wait for listens to be picked up by timescale writer
        return response


class APICompatIntegrationTestCase(APICompatServerTestCase, DatabaseTestCase, TimescaleTestCase):

    def setUp(self):
        APICompatServerTestCase.setUp(self)
        DatabaseTestCase.setUp(self)
        TimescaleTestCase.setUp(self)

    def tearDown(self):
        APICompatServerTestCase.tearDown(self)
        DatabaseTestCase.tearDown(self)
