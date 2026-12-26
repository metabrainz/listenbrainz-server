import json
from unittest import mock

import requests_mock

import listenbrainz.db.feedback as db_feedback
import listenbrainz.db.user as db_user
from listenbrainz import messybrainz
from listenbrainz.db import listens as listens_db
from listenbrainz.db.model.feedback import Feedback
from listenbrainz.tests.integration import IntegrationTestCase


class FeedbackAPITestCase(IntegrationTestCase):
    def setUp(self):
        super(FeedbackAPITestCase, self).setUp()
        self.user = db_user.get_or_create(self.db_conn, 1, "testuserpleaseignore")
        self.user2 = db_user.get_or_create(self.db_conn, 2, "anothertestuserpleaseignore")
        self.listens_conn = listens_db.engine.connect()

    def tearDown(self):
        self.listens_conn.close()
        super(FeedbackAPITestCase, self).tearDown()

    def insert_test_data(self, user_id):
        sample_feedback = [
            {
                "recording_msid": "d23f4719-9212-49f0-ad08-ddbfbfc50d6f",
                "score": 1
            },
            {
                "recording_msid": "222eb00d-9ead-42de-aec9-8f8c1509413d",
                "score": -1
            }
        ]
        for fb in sample_feedback:
            db_feedback.insert(
                self.db_conn,
                Feedback(
                    user_id=user_id,
                    recording_msid=fb["recording_msid"],
                    score=fb["score"]
                )
            )

        return sample_feedback

    def insert_test_data_with_mbid(self, user_id):
        sample_feedback = [
            {
                "recording_msid": "d23f4719-9212-49f0-ad08-ddbfbfc50d6f",
                "score": 1
            },
            {
                "recording_msid": "222eb00d-9ead-42de-aec9-8f8c1509413d",
                "score": -1
            },
            {
                "recording_mbid": "076255b4-1575-11ec-ac84-135bf6a670e3",
                "score": 1
            },
            {
                "recording_mbid": "1fd178b4-1575-11ec-b98a-d72392cd8c97",
                "score": -1
            }
        ]
        for fb in sample_feedback:
            db_feedback.insert(
                self.db_conn,
                Feedback(
                    user_id=user_id,
                    recording_msid=fb.get("recording_msid"),
                    recording_mbid=fb.get("recording_mbid"),
                    score=fb["score"]
                )
            )
        return sample_feedback

    def test_recording_feedback(self):
        """ Test for submission of valid feedback """
        feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 1
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        feedback = {
            "recording_mbid": "e7ebbb99-7346-4323-9541-dffae9e1003b",
            "score": -1
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        feedback = {
            "recording_mbid": "9d008211-c920-4ff7-a17f-b86e4246c58c",
            "recording_msid": "9541592c-0102-4b94-93cc-ee0f3cf83d64",
            "score": -1
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

    def test_recording_feedback_unauthorised_submission(self):
        """ Test for checking that unauthorized submissions return 401 """
        feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 1
        }

        # request with no authorization header
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            content_type="application/json"
        )
        self.assert401(response)
        self.assertEqual(response.json["code"], 401)

        # request with invalid authorization header
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token testtokenplsignore"},
            content_type="application/json"
        )
        self.assert401(response)
        self.assertEqual(response.json["code"], 401)

    def test_recording_feedback_json_with_missing_keys(self):
        """ Test for checking that submitting JSON with missing keys returns 400 """

        # submit a feedback without recording_msid key
        incomplete_feedback = {
            "score": 1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(incomplete_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "JSON document must contain either recording_msid or recording_mbid, and score top level keys"
        )

        # submit a feedback without score key
        incomplete_feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(incomplete_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "JSON document must contain either recording_msid or recording_mbid, and score top level keys")

        # submit an empty feedback
        empty_feedback = {}

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(empty_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "JSON document must contain either recording_msid or recording_mbid, and score top level keys"
        )

    def test_recording_feedback_json_with_extra_keys(self):
        """ Test to check submitting JSON with extra keys returns 400 """
        invalid_feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 1,
            "extra_key": "testvalueplsignore"
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(invalid_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(
            response.json["error"],
            "JSON document may only contain recording_msid, recording_mbid and score top level keys"
        )

    def test_recording_feedback_invalid_values(self):
        """ Test to check submitting invalid values in JSON returns 400 """

        # submit feedback with invalid recording_msid
        invalid_feedback = {
            "recording_msid": "invalid_recording_msid",
            "score": 1
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(invalid_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

        # submit feedback with invalid recording_mbid
        invalid_feedback = {
            "recording_mbid": "invalid_recording_mbid",
            "score": 1
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(invalid_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

        # submit feedback with invalid score
        invalid_feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 5
        }
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(invalid_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

        # submit feedback with invalid recording_msid and score
        invalid_feedback = {
            "recording_msid": "invalid_recording_msid",
            "score": 5
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(invalid_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

    def test_recording_feedback_null_body(self):
        """ Test that POST /1/feedback/recording-feedback returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(None),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_recording_msid_feedback_update_score(self):
        """
        Test to check that score gets updated when a user changes feedback score for a recording_msid
        i.e love to hate or vice-versa
        """

        # submit a feedback with score = 1
        feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_msid, feedback["recording_msid"])
        self.assertEqual(result[0].score, feedback["score"])

        # submit an updated feedback for the same recording_msid with new score = -1
        updated_feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": -1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(updated_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        # check that the record gets updated
        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_msid, updated_feedback["recording_msid"])
        self.assertEqual(result[0].score, updated_feedback["score"])

    def test_recording_mbid_feedback_update_score(self):
        """
        Test to check that score gets updated when a user changes feedback score for a recording_mbid
        i.e love to hate or vice-versa
        """

        # submit a feedback with score = 1
        feedback = {
            "recording_mbid": "076255b4-1575-11ec-ac84-135bf6a670e3",
            "score": 1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_mbid, feedback["recording_mbid"])
        self.assertEqual(result[0].score, feedback["score"])

        # submit an updated feedback for the same recording_mbid with new score = -1
        updated_feedback = {
            "recording_mbid": "076255b4-1575-11ec-ac84-135bf6a670e3",
            "score": -1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(updated_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        # check that the record gets updated
        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_mbid, updated_feedback["recording_mbid"])
        self.assertEqual(result[0].score, updated_feedback["score"])

    def test_recording_feedback_delete_when_score_is_zero(self):
        """
        Test to check that the feedback record gets deleted when a user removes feedback for a recording_msid
        by submitting a score = 0
        """

        # submit a feedback with score = 1
        feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_msid, feedback["recording_msid"])
        self.assertEqual(result[0].score, feedback["score"])

        # submit an updated feedback for the same recording_msid with new score = 0
        updated_feedback = {
            "recording_msid": "7babc9be-ca2b-4544-b932-7c9ab38770d6",
            "score": 0
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(updated_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        # check that the record gets deleted
        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 0)

    def test_recording_mbid_feedback_delete_when_score_is_zero(self):
        """
        Test to check that the feedback record gets deleted when a user removes feedback for a recording_mbid
        by submitting a score = 0
        """

        # submit a feedback with score = 1
        feedback = {
            "recording_mbid": "076255b4-1575-11ec-ac84-135bf6a670e3",
            "score": 1
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].user_id, self.user["id"])
        self.assertEqual(result[0].recording_mbid, feedback["recording_mbid"])
        self.assertEqual(result[0].score, feedback["score"])

        # submit an updated feedback for the same recording_mbid with new score = 0
        updated_feedback = {
            "recording_mbid": "076255b4-1575-11ec-ac84-135bf6a670e3",
            "score": 0
        }

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.recording_feedback"),
            data=json.dumps(updated_feedback),
            headers={"Authorization": "Token {}".format(self.user["auth_token"])},
            content_type="application/json"
        )
        self.assert200(response)
        self.assertEqual(response.json["status"], "ok")

        # check that the record gets deleted
        result = db_feedback.get_feedback_for_user(self.db_conn, self.listens_conn, self.user["id"], limit=25, offset=0)
        self.assertEqual(len(result), 0)

    def test_get_feedback_for_user(self):
        """ Test to make sure valid response is received """
        inserted_rows = self.insert_test_data(self.user["id"])

        response = self.client.get(
            self.custom_url_for("feedback_api_v1.get_feedback_for_user", user_name=self.user["musicbrainz_id"]))
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[1]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[1]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[1]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_user_invalid_user(self):
        """ Test to make sure that the API sends 404 if user does not exist. """
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user", user_name="nouser"))
        self.assert404(response)
        self.assertEqual(response.json["error"], "Cannot find user: nouser")

    def test_get_feedback_for_user_with_score_param(self):
        """ Test to make sure valid response is received when score param is passed """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        # pass score = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"score": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], 2)  # Only count feedback for this score = 1
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], None)
        self.assertEqual(feedback[0]["recording_mbid"], inserted_rows[2]["recording_mbid"])
        self.assertEqual(feedback[0]["score"], 1)

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[1]["recording_mbid"], None)
        self.assertEqual(feedback[1]["score"], 1)

        # pass score = -1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"score": -1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], 2)  # Only count feedback for score = -1
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], None)
        self.assertEqual(feedback[0]["recording_mbid"], inserted_rows[3]["recording_mbid"])
        self.assertEqual(feedback[0]["score"], -1)

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], inserted_rows[1]["recording_msid"])
        self.assertEqual(feedback[1]["recording_mbid"], None)
        self.assertEqual(feedback[1]["score"], -1)

    def test_get_feedback_for_user_with_invalid_score_param(self):
        """ Test to make sure 400 response is received if score argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])

        # pass non-int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"score": "invalid_score"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid score argument: invalid_score")

        # pass invalid int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"score": 10})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Score can have a value of 1 or -1.")

    def test_get_feedback_for_user_with_count_param(self):
        """ Test to make sure valid response is received when count param is passed """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"count": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], None)
        self.assertEqual(feedback[0]["recording_mbid"], inserted_rows[3]["recording_mbid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[3]["score"])

    def test_get_feedback_for_user_with_invalid_count_param(self):
        """ Test to make sure 400 response is received if count argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])

        # pass non-int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"count": "invalid_count"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

        # pass negative int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"count": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

    def test_get_feedback_for_user_with_offset_param(self):
        """ Test to make sure valid response is received when offset param is passed """
        inserted_rows = self.insert_test_data(self.user["id"])

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"offset": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 1)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_user_with_invalid_offset_param(self):
        """ Test to make sure 400 response is received if offset argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])

        # pass non-int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"offset": "invalid_offset"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

        # pass negative int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"offset": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

    def test_get_feedback_for_recording(self):
        """ Test to make sure valid response is received """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1))
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_recording_mbid(self):
        """ Test to make sure valid response is received for recording mbid feedback """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])
        inserted_rows = self.insert_test_data_with_mbid(self.user2["id"])

        rec_mbid = inserted_rows[2]["recording_mbid"]

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid))
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], None)
        self.assertEqual(feedback[0]["recording_mbid"], rec_mbid)
        self.assertEqual(feedback[0]["score"], inserted_rows[2]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], None)
        self.assertEqual(feedback[1]["recording_mbid"], rec_mbid)
        self.assertEqual(feedback[1]["score"], inserted_rows[2]["score"])

    def test_get_feedback_for_recording_invalid_recording_msid(self):
        """ Test to make sure that the API sends 404 if recording_msid is invalid. """
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid="invalid_recording_msid"))
        self.assert400(response)
        self.assertEqual(response.json["error"], "invalid_recording_msid msid format invalid.")

    def test_get_feedback_for_recording_mbid_invalid_recording_msid(self):
        """ Test to make sure that the API sends 404 if recording_mbid is invalid. """
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid="invalid_recording_mbid"))
        self.assert400(response)
        self.assertEqual(response.json["error"], "invalid_recording_mbid mbid format invalid.")

    def test_get_feedback_for_recording_with_score_param(self):
        """ Test to make sure valid response is received when score param is passed """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass score = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"score": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

        # pass score = -1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"score": -1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 0)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 0)

    def test_get_feedback_for_recording_mbid_with_score_param(self):
        """ Test to make sure valid response is received when score param is passed """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])
        inserted_rows = self.insert_test_data_with_mbid(self.user2["id"])

        rec_mbid_1 = inserted_rows[2]["recording_mbid"]

        # pass score = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"score": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 2)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_mbid"], rec_mbid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[2]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_mbid"], rec_mbid_1)
        self.assertEqual(feedback[1]["score"], inserted_rows[2]["score"])

        # pass score = -1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"score": -1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 0)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 0)

    def test_get_feedback_for_recording_with_invalid_score_param(self):
        """ Test to make sure 400 response is received if score argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass non-int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1),
                                   query_string={"score": "invalid_score"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid score argument: invalid_score")

        # pass invalid int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"score": 10})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Score can have a value of 1 or -1.")

    def test_get_feedback_for_recording_mbid_with_invalid_score_param(self):
        """ Test to make sure 400 response is received if score argument is not valid """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])
        inserted_rows = self.insert_test_data_with_mbid(self.user2["id"])

        rec_mbid_1 = inserted_rows[2]["recording_mbid"]

        # pass non-int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1),
                                   query_string={"score": "invalid_score"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid score argument: invalid_score")

        # pass invalid int value to score
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"score": 10})
        self.assert400(response)
        self.assertEqual(response.json["error"], "Score can have a value of 1 or -1.")

    def test_get_feedback_for_recording_with_count_param(self):
        """ Test to make sure valid response is received when count param is passed """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"count": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_recording_mbid_with_count_param(self):
        """ Test to make sure valid response is received when count param is passed """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])
        inserted_rows = self.insert_test_data_with_mbid(self.user2["id"])

        rec_mbid_1 = inserted_rows[3]["recording_mbid"]

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"count": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 0)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user2["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_mbid"], rec_mbid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[3]["score"])

    def test_get_feedback_for_recording_with_invalid_count_param(self):
        """ Test to make sure 400 response is received if count argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass non-int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1),
                                   query_string={"count": "invalid_count"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

        # pass negative int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"count": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

    def test_get_feedback_for_recording_mbid_with_invalid_count_param(self):
        """ Test to make sure 400 response is received if count argument is not valid """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        rec_mbid_1 = inserted_rows[2]["recording_mbid"]

        # pass non-int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1),
                                   query_string={"count": "invalid_count"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

        # pass negative int value to count
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"count": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'count' should be a non-negative integer")

    def test_get_feedback_for_recording_with_offset_param(self):
        """ Test to make sure valid response is received when offset param is passed """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"offset": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], len(inserted_rows))
        self.assertEqual(data["offset"], 1)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], rec_msid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_recording_mbid_with_offset_param(self):
        """ Test to make sure valid response is received when offset param is passed """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])
        inserted_rows = self.insert_test_data_with_mbid(self.user2["id"])

        rec_mbid_1 = inserted_rows[3]["recording_mbid"]

        # pass count = 1
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"offset": 1})
        self.assert200(response)
        data = json.loads(response.data)

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 1)

        feedback = data["feedback"]  # sorted in descending order of their creation
        self.assertEqual(len(feedback), 1)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_mbid"], rec_mbid_1)
        self.assertEqual(feedback[0]["score"], inserted_rows[3]["score"])

    def test_get_feedback_for_recording_with_invalid_offset_param(self):
        """ Test to make sure 400 response is received if offset argument is not valid """
        inserted_rows = self.insert_test_data(self.user["id"])
        inserted_rows = self.insert_test_data(self.user2["id"])

        rec_msid_1 = inserted_rows[0]["recording_msid"]

        # pass non-int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1),
                                   query_string={"offset": "invalid_offset"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

        # pass negative int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_msid",
                                                       recording_msid=rec_msid_1), query_string={"offset": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

    def test_get_feedback_for_recording_mbid_with_invalid_offset_param(self):
        """ Test to make sure 400 response is received if offset argument is not valid """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        rec_mbid_1 = inserted_rows[3]["recording_mbid"]

        # pass non-int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1),
                                   query_string={"offset": "invalid_offset"})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

        # pass negative int value to offset
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recording_mbid",
                                                       recording_mbid=rec_mbid_1), query_string={"offset": -1})
        self.assert400(response)
        self.assertEqual(response.json["error"], "'offset' should be a non-negative integer")

    def _test_get_feedback_for_recordings_for_user_valid(self, fallback):
        param = "recordings" if fallback else "recording_msids"
        inserted_rows = self.insert_test_data(self.user["id"])

        # recording_msids for which feedback records are inserted
        recordings = inserted_rows[0]["recording_msid"] + "," + inserted_rows[1]["recording_msid"]

        # recording_msid for which feedback record doesn't exist
        non_existing_rec_msid = "b83fd3c3-449c-49be-a874-31d7cf26d946"
        recordings = recordings + "," + non_existing_rec_msid

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={param: recordings})
        self.assert200(response)
        data = json.loads(response.data)

        feedback = data["feedback"]
        self.assertEqual(len(feedback), 3)

        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

        self.assertEqual(feedback[1]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[1]["recording_msid"], inserted_rows[1]["recording_msid"])
        self.assertEqual(feedback[1]["score"], inserted_rows[1]["score"])

        self.assertEqual(feedback[2]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[2]["recording_msid"], non_existing_rec_msid)
        self.assertEqual(feedback[2]["score"], 0)

    def test_get_feedback_for_recordings_for_user(self):
        """ Test to make sure valid response is received when recording_msids is used and when fallback recordings
         parameter used """
        self._test_get_feedback_for_recordings_for_user_valid(True)
        self._test_get_feedback_for_recordings_for_user_valid(False)

    def test_get_feedback_for_recordings_for_user_valid_mbids(self):
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        # recording_msids for which feedback records are inserted
        recordings = inserted_rows[0]["recording_msid"] + "," + inserted_rows[1]["recording_msid"]

        # recording_msid for which feedback record doesn't exist
        non_existing_rec_msid = "b83fd3c3-449c-49be-a874-31d7cf26d946"
        recordings = recordings + "," + non_existing_rec_msid

        # recording_msids for which feedback records are inserted
        recording_mbids = inserted_rows[2]["recording_mbid"] + "," + inserted_rows[3]["recording_mbid"]

        # recording_mbid for which feedback record doesn't exist
        non_existing_rec_mbid = "6a221fda-2200-11ec-ac7d-dfa16a57158f"
        recording_mbids = recording_mbids + "," + non_existing_rec_mbid

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"recording_msids": recordings, "recording_mbids": recording_mbids})
        self.assert200(response)
        data = json.loads(response.data)

        feedback = data["feedback"]
        self.assertEqual(len(feedback), 6)

        expected = [
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[3]["recording_mbid"],
                "score": inserted_rows[3]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[2]["recording_mbid"],
                "score": inserted_rows[2]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": non_existing_rec_mbid,
                "score": 0,
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": non_existing_rec_msid,
                "recording_mbid": None,
                "score": 0,
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": inserted_rows[0]["recording_msid"],
                "recording_mbid": None,
                "score": inserted_rows[0]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": inserted_rows[1]["recording_msid"],
                "recording_mbid": None,
                "score": inserted_rows[1]["score"],
                "created": None,
                "track_metadata": None
            }
        ]
        self.assertCountEqual(feedback, expected)

    def test_get_feedback_for_recordings_for_user_invalid_user(self):
        """ Test to make sure that the API sends 404 if user does not exist. """
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_user", user_name="nouser"))
        self.assert404(response)
        self.assertEqual(response.json["error"], "Cannot find user: nouser")

    def test_get_feedback_for_recordings_for_user_no_recordings(self):
        """ Test to make sure that the API sends 400 if param recordings is not passed or is empty. """
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]))  # missing recordings param
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"recordings": ""})  # empty string
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"recording_msids": ""})  # empty string
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"recording_mbidss": ""})  # empty string
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

    def test_get_feedback_for_recordings_for_user_invalid_recording(self):
        """ Test to make sure that the API sends 400 if params recordings has invalid recording_msid. """
        inserted_rows = self.insert_test_data(self.user["id"])

        recordings = ""
        # recording_msids for which feedback records are inserted
        for row in inserted_rows:
            recordings += row["recording_msid"] + ","

        # invalid recording_msid
        invalid_rec_msid = "invalid_recording_msid"

        recordings += invalid_rec_msid
        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={"recording_msids": recordings})  # recording_msids has invalid recording_msid
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

        response = self.client.get(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_get",
                                                       user_name=self.user["musicbrainz_id"]),
                                   query_string={
                                       "recording_mbids": recordings})  # recording_mbids has invalid recording_msid
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

    def test_get_feedback_for_recordings_for_post_method_for_user_valid_mbids(self):
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        # recording_msids for which feedback records are inserted
        recordings = [inserted_rows[0]["recording_msid"], inserted_rows[1]["recording_msid"]]

        # recording_msid for which feedback record doesn't exist
        non_existing_rec_msid = "b83fd3c3-449c-49be-a874-31d7cf26d946"
        recordings.append(non_existing_rec_msid)

        # recording_msids for which feedback records are inserted
        recording_mbids = [inserted_rows[2]["recording_mbid"], inserted_rows[3]["recording_mbid"]]

        # recording_mbid for which feedback record doesn't exist
        non_existing_rec_mbid = "6a221fda-2200-11ec-ac7d-dfa16a57158f"
        recording_mbids.append(non_existing_rec_mbid)

        response = self.client.post(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                                        user_name=self.user["musicbrainz_id"]),
                                    data=json.dumps({"recording_msids": recordings, "recording_mbids": recording_mbids}),
                                    content_type="application/json")

        self.assert200(response)
        data = json.loads(response.data)

        feedback = data["feedback"]
        self.assertEqual(len(feedback), 6)

        expected = [
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[3]["recording_mbid"],
                "score": inserted_rows[3]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[2]["recording_mbid"],
                "score": inserted_rows[2]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": non_existing_rec_mbid,
                "score": 0,
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": non_existing_rec_msid,
                "recording_mbid": None,
                "score": 0,
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": inserted_rows[0]["recording_msid"],
                "recording_mbid": None,
                "score": inserted_rows[0]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": inserted_rows[1]["recording_msid"],
                "recording_mbid": None,
                "score": inserted_rows[1]["score"],
                "created": None,
                "track_metadata": None
            }
        ]
        self.assertCountEqual(feedback, expected)

    def test_get_feedback_for_recordings_for_user_for_post_method_no_recordings(self):
        """ Test to make sure that the API sends 400 if body data recording_msids or recording_mbids is not passed or is empty. """
        response = self.client.post(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                                        user_name=self.user["musicbrainz_id"]),
                                    data=json.dumps({"recording_msids": []}),  # empty list
                                    content_type="application/json")
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

        response = self.client.post(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                                        user_name=self.user["musicbrainz_id"]),
                                    data=json.dumps({"recording_mbids": []}),  # empty list
                                    content_type="application/json")
        self.assert400(response)
        self.assertEqual(response.json["error"], "No valid recording msid or recording mbid found.")

    def test_get_feedback_for_recordings_for_user_for_post_method_null_body(self):
        """ Test to make sure that the API sends 400 if the request body is null. """
        response = self.client.post(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                                        user_name=self.user["musicbrainz_id"]),
                                    data=json.dumps(None),
                                    content_type="application/json")
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")

    def test_get_feedback_for_recordings_for_user_for_post_method_null_msids(self):
        """ Test that a null recording_msids list with a valid recording_mbids list still returns 200. """
        inserted_rows = self.insert_test_data_with_mbid(self.user["id"])

        recording_mbids = [inserted_rows[2]["recording_mbid"], inserted_rows[3]["recording_mbid"]]
        non_existing_rec_mbid = "6a221fda-2200-11ec-ac7d-dfa16a57158f"
        recording_mbids.append(non_existing_rec_mbid)

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                user_name=self.user["musicbrainz_id"]),
            data=json.dumps({"recording_msids": None, "recording_mbids": recording_mbids}),
            content_type="application/json"
        )
        self.assert200(response)
        feedback = response.json["feedback"]
        self.assertEqual(len(feedback), 3)

        expected = [
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[3]["recording_mbid"],
                "score": inserted_rows[3]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": inserted_rows[2]["recording_mbid"],
                "score": inserted_rows[2]["score"],
                "created": None,
                "track_metadata": None
            },
            {
                "user_id": self.user["musicbrainz_id"],
                "recording_msid": None,
                "recording_mbid": non_existing_rec_mbid,
                "score": 0,
                "created": None,
                "track_metadata": None
            }
        ]
        self.assertCountEqual(feedback, expected)

    def test_get_feedback_for_recordings_for_user_for_post_method_null_mbids(self):
        """ Test that a null recording_mbids list with a valid recording_msids list still returns 200. """
        inserted_rows = self.insert_test_data(self.user["id"])

        response = self.client.post(
            self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                user_name=self.user["musicbrainz_id"]),
            data=json.dumps({
                "recording_msids": [inserted_rows[0]["recording_msid"]],
                "recording_mbids": None,
            }),
            content_type="application/json"
        )
        self.assert200(response)
        feedback = response.json["feedback"]
        self.assertEqual(len(feedback), 1)
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])

    def test_get_feedback_for_recordings_for_post_method_for_user_invalid_recording(self):
        """ Test to make sure that the API sends 400 if body data recording_msids has invalid recording_msid. """
        inserted_rows = self.insert_test_data(self.user["id"])

        recordings = []
        # recording_msids for which feedback records are inserted
        for row in inserted_rows:
            recordings.append(row["recording_msid"])

        # invalid recording_msid
        invalid_rec_msid = "invalid_recording_msid"

        recordings.append(invalid_rec_msid)
        response = self.client.post(self.custom_url_for("feedback_api_v1.get_feedback_for_recordings_for_user_post",
                                                        user_name=self.user["musicbrainz_id"]),
                                    data=json.dumps({"recording_msids": recordings}),
                                    content_type="application/json")
        self.assert400(response)
        self.assertEqual(response.json["code"], 400)

    def _insert_feedback_with_metadata(self, user_id):
        recordings = [
            {
                "title": "Strangers",
                "artist": "Portishead",
                "release": "Dummy"
            },
            {
                "title": "Wicked Game",
                "artist": "Tom Ellis",
                "release": "Lucifer"
            }
        ]
        submitted_data = messybrainz.insert_all_in_transaction(self.listens_conn, recordings)

        sample_feedback = [
            {
                "recording_msid": submitted_data[0],
                "score": 1
            },
            {
                "recording_msid": submitted_data[1],
                "score": -1
            }
        ]
        for fb in sample_feedback:
            db_feedback.insert(
                self.db_conn,
                Feedback(
                    user_id=user_id,
                    recording_msid=fb["recording_msid"],
                    score=fb["score"]
                )
            )
        return sample_feedback

    def test_feedback_view(self):
        # user.taste endpoint queries recording feedback with metadata which loads
        # data from msb so insert recordings into msb as well, otherwise the test will fail
        inserted_rows = self._insert_feedback_with_metadata(self.user["id"])

        # Fetch loved page
        r = self.client.post(self.custom_url_for('user.taste', user_name=self.user['musicbrainz_id']))
        self.assert200(r)
        json_response = r.json

        self.assertEqual(json_response['feedback_count'], 1)
        self.assertEqual(json_response['active_section'], 'taste')
        feedback = json_response["feedback"]

        self.assertEqual(len(feedback), 1)
        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[0]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[0]["score"])
        self.assertNotEqual(feedback[0]["created"], "")

        # Fetch hated page
        r = self.client.post(self.custom_url_for('user.taste', user_name=self.user['musicbrainz_id'], score=-1))
        self.assert200(r)
        json_response = r.json

        self.assertEqual(json_response['feedback_count'], 1)
        self.assertEqual(json_response['active_section'], 'taste')
        feedback = json_response["feedback"]

        self.assertEqual(len(feedback), 1)
        self.assertEqual(feedback[0]["user_id"], self.user["musicbrainz_id"])
        self.assertEqual(feedback[0]["recording_msid"], inserted_rows[1]["recording_msid"])
        self.assertEqual(feedback[0]["score"], inserted_rows[1]["score"])
        self.assertNotEqual(feedback[0]["created"], "")

    @mock.patch("listenbrainz.domain.audioscrobbler.load_recordings_from_tracks")
    @requests_mock.Mocker()
    def test_lastfm_feedback_import(self, mock_load_recordings, mock_requests):
        with open(self.path_to_data_file("lastfm_loved_tracks_1.json")) as f:
            page_1 = json.load(f)
        with open(self.path_to_data_file("lastfm_loved_tracks_2.json")) as f:
            page_2 = json.load(f)
        mock_requests.get("https://ws.audioscrobbler.com/2.0/", [
            {"json": page_1, "status_code": 200},
            {"json": page_2, "status_code": 200}
        ])
        mock_load_recordings.return_value = {
            "07e81754-518c-4e3b-8671-c5df5643dad0": "7ac86b1a-d183-40ca-9d41-df2d90681ffd",
            "018dfa9b-7a80-3997-b64e-8520488656a1": "9d0c31ef-257a-41af-9a8c-f28a5cd87467",
            "2446a9ae-6e63-3273-bfc9-58eed8571d7a": "f53937b3-f6dc-450c-8d57-bbc667d8af23"
        }
        expected_msid = messybrainz.submit_recording(self.listens_conn, "Let Me Love You", "ariana grande")
        self.listens_conn.commit()

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "lastfm", "user_name": "lucifer"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json"
        )
        self.assert200(r)
        self.assertDictEqual(r.json, {
            "total": 8,
            "imported": 6,
        })
        r = self.client.get(
            self.custom_url_for("feedback_api_v1.get_feedback_for_user", user_name=self.user["musicbrainz_id"]))
        print(r.json)

        data = r.json
        self.assertEqual(data["count"], 6)
        self.assertEqual(data["total_count"], 6)
        self.assertEqual(data["offset"], 0)
        expected_mbids = [
            "7ac86b1a-d183-40ca-9d41-df2d90681ffd",
            "9d0c31ef-257a-41af-9a8c-f28a5cd87467",
            "f53937b3-f6dc-450c-8d57-bbc667d8af23"
        ]
        received_mbids = {f["recording_mbid"] for f in data["feedback"]}
        received_msids = {f["recording_msid"] for f in data["feedback"]}
        for mbid in expected_mbids:
            self.assertIn(mbid, received_mbids)
        self.assertIn(expected_msid, received_msids)

    @mock.patch("listenbrainz.domain.audioscrobbler.load_recordings_from_tracks")
    @requests_mock.Mocker()
    def test_librefm_feedback_import(self, mock_load_recordings, mock_requests):
        """Test importing loved tracks from Libre.fm via the /import endpoint.
        Uses real Libre.fm data where tracks have no MBIDs, so all go through the MSID path."""
        with open(self.path_to_data_file("librefm_loved_tracks_1.json")) as f:
            page_1 = json.load(f)
        with open(self.path_to_data_file("librefm_loved_tracks_2.json")) as f:
            page_2 = json.load(f)
        mock_requests.get("https://libre.fm/2.0/", [
            {"json": page_1, "status_code": 200},
            {"json": page_2, "status_code": 200}
        ])
        # No track MBIDs in Libre.fm data, so load_recordings_from_tracks returns empty
        mock_load_recordings.return_value = {}
        # Pre-insert MessyBrainz submissions so bulk_get_msids can match them
        expected_msid_1 = messybrainz.submit_recording(self.listens_conn, "Die Yung", "Death Souljah")
        expected_msid_2 = messybrainz.submit_recording(self.listens_conn, "KNOW MY NAME", "aeter")
        self.listens_conn.commit()

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "librefm", "user_name": "usomi"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json"
        )
        self.assert200(r)
        self.assertDictEqual(r.json, {
            "total": 6,
            "imported": 2,
        })
        r = self.client.get(
            self.custom_url_for("feedback_api_v1.get_feedback_for_user", user_name=self.user["musicbrainz_id"]))

        data = r.json
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["offset"], 0)
        received_msids = {f["recording_msid"] for f in data["feedback"]}
        self.assertIn(expected_msid_1, received_msids)
        self.assertIn(expected_msid_2, received_msids)

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    @mock.patch("listenbrainz.domain.navidrome.MBIDMapper.search")
    @requests_mock.Mocker()
    def test_navidrome_feedback_import(self, mock_mapper_search, mock_get_user, mock_requests):
        """Test importing starred tracks from a Navidrome instance (local or remote)
        via the /feedback/import endpoint.

        Mocks:
        - NavidromeService.get_user: returns fake connection credentials so no DB row needed.
        - MBIDMapper.search: returns a canned high-quality match to avoid needing a running mapper.
        - requests_mock: fakes the Subsonic /rest/getStarred HTTP response.
        """
        INSTANCE_URL = "http://localhost:4533"
        TOKEN = "abc123"
        SALT = "987654"
        USERNAME = "testnavuser"
        MBID_1 = "7ac86b1a-d183-40ca-9d41-df2d90681ffd"
        MBID_2 = "9d0c31ef-257a-41af-9a8c-f28a5cd87467"

        # Fake a stored Navidrome connection
        mock_get_user.return_value = {
            "instance_url": INSTANCE_URL,
            "md5_auth_token": TOKEN,
            "salt": SALT,
            "username": USERNAME,
        }

        # MBIDMapper returns a high-quality match for every song
        from listenbrainz.mbid_mapping_writer.mbid_mapper import MATCH_TYPE_HIGH_QUALITY
        mock_mapper_search.side_effect = [
            {"recording_mbid": MBID_1, "match_type": MATCH_TYPE_HIGH_QUALITY},
            {"recording_mbid": MBID_2, "match_type": MATCH_TYPE_HIGH_QUALITY},
        ]

        # Fake Navidrome /rest/getStarred response with 2 starred songs
        mock_requests.get(
            f"{INSTANCE_URL}/rest/getStarred",
            json={
                "subsonic-response": {
                    "status": "ok",
                    "starred": {
                        "song": [
                            {
                                "id": "1",
                                "title": "Song One",
                                "artist": "Artist One",
                                "album": "Album One",
                                "starred": "2024-01-15T10:00:00Z",
                            },
                            {
                                "id": "2",
                                "title": "Song Two",
                                "artist": "Artist Two",
                                "album": "Album Two",
                                "starred": "2024-02-20T12:30:00Z",
                            },
                        ]
                    },
                }
            },
            status_code=200,
        )

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        self.assert200(r)
        data = r.json
        self.assertEqual(data["total_found"], 2)
        self.assertEqual(data["total_mapped"], 2)
        self.assertEqual(data["total_imported"], 2)

        # Verify the feedback was actually written to the DB
        feedback_response = self.client.get(
            self.custom_url_for(
                "feedback_api_v1.get_feedback_for_user",
                user_name=self.user["musicbrainz_id"],
            )
        )
        self.assert200(feedback_response)
        fb_data = feedback_response.json
        self.assertEqual(fb_data["total_count"], 2)
        received_mbids = {f["recording_mbid"] for f in fb_data["feedback"]}
        self.assertIn(MBID_1, received_mbids)
        self.assertIn(MBID_2, received_mbids)
        # All imported as loved (score = 1)
        for f in fb_data["feedback"]:
            self.assertEqual(f["score"], 1)

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    def test_navidrome_feedback_import_not_connected(self, mock_get_user):
        """Test that importing from Navidrome when no account is connected returns 400."""
        mock_get_user.return_value = None

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        self.assert400(r)
        self.assertIn("not connected", r.json["error"].lower())

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    @requests_mock.Mocker()
    def test_navidrome_feedback_import_server_error(self, mock_get_user, mock_requests):
        """Test that a Navidrome server error (network failure) is handled gracefully."""
        INSTANCE_URL = "http://localhost:4533"

        mock_get_user.return_value = {
            "instance_url": INSTANCE_URL,
            "md5_auth_token": "token",
            "salt": "salt",
            "username": "user",
        }
        import requests as _requests
        # Simulate a connection error from the Navidrome server.
        # Must be a requests.RequestException subclass so import_starred_tracks catches it.
        mock_requests.get(
            f"{INSTANCE_URL}/rest/getStarred",
            exc=_requests.exceptions.ConnectionError("Connection refused"),
        )

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        # ExternalServiceError is caught in import_feedback and returned as 400
        self.assert400(r)
        self.assertIn("navidrome", r.json["error"].lower())

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    @mock.patch("listenbrainz.domain.navidrome.MBIDMapper.search")
    @requests_mock.Mocker()
    def test_navidrome_feedback_import_uses_navidrome_mbid_directly(
        self, mock_mapper_search, mock_get_user, mock_requests
    ):
        """When Navidrome returns a musicBrainzId on the song object (OpenSubsonic
        extension), it should be used directly without ever calling MBIDMapper.
        """
        INSTANCE_URL = "http://localhost:4533"
        MBID_1 = "7ac86b1a-d183-40ca-9d41-df2d90681ffd"
        MBID_2 = "9d0c31ef-257a-41af-9a8c-f28a5cd87467"

        mock_get_user.return_value = {
            "instance_url": INSTANCE_URL,
            "md5_auth_token": "abc",
            "salt": "xyz",
            "username": "navuser",
        }

        mock_requests.get(
            f"{INSTANCE_URL}/rest/getStarred",
            json={
                "subsonic-response": {
                    "status": "ok",
                    "starred": {
                        "song": [
                            {
                                "id": "1",
                                "title": "Tagged Track One",
                                "artist": "Artist One",
                                "album": "Album One",
                                "starred": "2024-03-01T08:00:00Z",
                                "musicBrainzId": MBID_1,
                            },
                            {
                                "id": "2",
                                "title": "Tagged Track Two",
                                "artist": "Artist Two",
                                "album": "Album Two",
                                "starred": "2024-03-02T09:00:00Z",
                                "musicBrainzId": MBID_2,
                            },
                        ]
                    },
                }
            },
            status_code=200,
        )

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        self.assert200(r)
        data = r.json
        self.assertEqual(data["total_found"], 2)
        self.assertEqual(data["total_mapped"], 2)
        self.assertEqual(data["total_imported"], 2)

        # MBIDMapper should never have been called — the embedded IDs are enough
        mock_mapper_search.assert_not_called()

        # Verify the correct MBIDs landed in the feedback table
        feedback_response = self.client.get(
            self.custom_url_for(
                "feedback_api_v1.get_feedback_for_user",
                user_name=self.user["musicbrainz_id"],
            )
        )
        self.assert200(feedback_response)
        fb_data = feedback_response.json
        self.assertEqual(fb_data["total_count"], 2)
        received_mbids = {f["recording_mbid"] for f in fb_data["feedback"]}
        self.assertIn(MBID_1, received_mbids)
        self.assertIn(MBID_2, received_mbids)

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    @mock.patch("listenbrainz.domain.navidrome.MBIDMapper.search")
    @requests_mock.Mocker()
    def test_navidrome_feedback_import_mixed_mbid_and_mapper(
        self, mock_mapper_search, mock_get_user, mock_requests
    ):
        """When some songs have musicBrainzId and others don't, the MBID path is
        used for tagged tracks and MBIDMapper is called only for untagged ones.
        """
        INSTANCE_URL = "http://localhost:4533"
        DIRECT_MBID = "7ac86b1a-d183-40ca-9d41-df2d90681ffd"   # from Navidrome tag
        MAPPED_MBID = "9d0c31ef-257a-41af-9a8c-f28a5cd87467"   # from MBIDMapper

        mock_get_user.return_value = {
            "instance_url": INSTANCE_URL,
            "md5_auth_token": "abc",
            "salt": "xyz",
            "username": "navuser",
        }

        from listenbrainz.mbid_mapping_writer.mbid_mapper import MATCH_TYPE_HIGH_QUALITY
        mock_mapper_search.return_value = {
            "recording_mbid": MAPPED_MBID,
            "match_type": MATCH_TYPE_HIGH_QUALITY,
        }

        mock_requests.get(
            f"{INSTANCE_URL}/rest/getStarred",
            json={
                "subsonic-response": {
                    "status": "ok",
                    "starred": {
                        "song": [
                            {
                                "id": "1",
                                "title": "Picard-Tagged Track",
                                "artist": "Artist One",
                                "album": "Album One",
                                "starred": "2024-04-01T10:00:00Z",
                                "musicBrainzId": DIRECT_MBID,  # tagged
                            },
                            {
                                "id": "2",
                                "title": "Untagged Track",
                                "artist": "Artist Two",
                                "album": "Album Two",
                                "starred": "2024-04-02T11:00:00Z",
                                # no musicBrainzId — should fall through to mapper
                            },
                        ]
                    },
                }
            },
            status_code=200,
        )

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        self.assert200(r)
        data = r.json
        self.assertEqual(data["total_found"], 2)
        self.assertEqual(data["total_mapped"], 2)
        self.assertEqual(data["total_imported"], 2)

        # Mapper called exactly once — only for the untagged track
        mock_mapper_search.assert_called_once()

        feedback_response = self.client.get(
            self.custom_url_for(
                "feedback_api_v1.get_feedback_for_user",
                user_name=self.user["musicbrainz_id"],
            )
        )
        self.assert200(feedback_response)
        fb_data = feedback_response.json
        received_mbids = {f["recording_mbid"] for f in fb_data["feedback"]}
        self.assertIn(DIRECT_MBID, received_mbids)
        self.assertIn(MAPPED_MBID, received_mbids)

    @mock.patch("listenbrainz.domain.navidrome.NavidromeService.get_user")
    @mock.patch("listenbrainz.domain.navidrome.MBIDMapper.search")
    @requests_mock.Mocker()
    def test_navidrome_feedback_import_skips_unmatched_untagged_songs(
        self, mock_mapper_search, mock_get_user, mock_requests
    ):
        """Untagged songs for which MBIDMapper returns no acceptable match should
        be silently skipped; they must not appear in the feedback table.
        """
        INSTANCE_URL = "http://localhost:4533"
        GOOD_MBID = "7ac86b1a-d183-40ca-9d41-df2d90681ffd"

        mock_get_user.return_value = {
            "instance_url": INSTANCE_URL,
            "md5_auth_token": "abc",
            "salt": "xyz",
            "username": "navuser",
        }

        from listenbrainz.mbid_mapping_writer.mbid_mapper import MATCH_TYPE_HIGH_QUALITY
        # First song: good mapper match.  Second: mapper returns None (no match).
        mock_mapper_search.side_effect = [
            {"recording_mbid": GOOD_MBID, "match_type": MATCH_TYPE_HIGH_QUALITY},
            None,
        ]

        mock_requests.get(
            f"{INSTANCE_URL}/rest/getStarred",
            json={
                "subsonic-response": {
                    "status": "ok",
                    "starred": {
                        "song": [
                            {
                                "id": "1",
                                "title": "Matchable Track",
                                "artist": "Artist One",
                                "album": "Album One",
                                "starred": "2024-05-01T10:00:00Z",
                            },
                            {
                                "id": "2",
                                "title": "Obscure Track No One Knows",
                                "artist": "Unknown Artist",
                                "album": "Unknown Album",
                                "starred": "2024-05-02T11:00:00Z",
                                # mapper will return None for this one
                            },
                        ]
                    },
                }
            },
            status_code=200,
        )

        r = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps({"service": "navidrome"}),
            headers={"Authorization": f'Token {self.user["auth_token"]}'},
            content_type="application/json",
        )
        self.assert200(r)
        data = r.json
        self.assertEqual(data["total_found"], 2)
        self.assertEqual(data["total_mapped"], 1)   # only one was matched
        self.assertEqual(data["total_imported"], 1)

        feedback_response = self.client.get(
            self.custom_url_for(
                "feedback_api_v1.get_feedback_for_user",
                user_name=self.user["musicbrainz_id"],
            )
        )
        self.assert200(feedback_response)
        fb_data = feedback_response.json
        self.assertEqual(fb_data["total_count"], 1)
        self.assertEqual(fb_data["feedback"][0]["recording_mbid"], GOOD_MBID)

    def test_import_feedback_null_body(self):
        """ Test that POST /1/feedback/import returns 400 when body is null. """
        response = self.client.post(
            self.custom_url_for("feedback_api_v1.import_feedback"),
            data=json.dumps(None),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="application/json",
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Request body must be a JSON object.")