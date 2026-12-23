from unittest import mock

from listenbrainz.tests.integration import IntegrationTestCase
from listenbrainz.webserver import db_conn


class DonorAPITestCase(IntegrationTestCase):

    def test_all_flairs_does_not_hold_connection_while_checking_donors(self):
        def check_donors(meb_conn, musicbrainz_row_ids):
            self.assertTrue(db_conn.closed)
            return {}

        with mock.patch("listenbrainz.webserver.views.donor_api.are_users_eligible_donors",
                        side_effect=check_donors) as check:
            response = self.client.get(self.custom_url_for("donor_api_v1.all_flairs"))

        self.assertEqual(response.status_code, 200)
        check.assert_called_once()
