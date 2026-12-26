from listenbrainz.tests.integration import IntegrationTestCase


class PopularityAPITestCase(IntegrationTestCase):

    def test_popularity_recording_null_body(self):
        """ Test the POST /1/popularity/recording returns 400 when the body is null. """
        response = self.client.post(
            self.custom_url_for("popularity_api_v1.popularity_recording"),
            data="null",
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_popularity_recording_null_mbids(self):
        """ Test that POST /1/popularity/recording returns 400 when recording_mbids is null. """
        response = self.client.post(
            self.custom_url_for("popularity_api_v1.popularity_recording"),
            json={"recording_mbids": None},
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "recording_mbids JSON element must be present and contain a list of recording_mbids",
        )