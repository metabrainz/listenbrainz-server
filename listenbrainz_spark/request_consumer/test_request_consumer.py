from unittest import TestCase
from unittest.mock import patch, MagicMock

from amqp.exceptions import PreconditionFailed

from listenbrainz_spark.request_consumer.request_consumer import RequestConsumer


class RequestConsumerTestCase(TestCase):

    def setUp(self):
        self.consumer = RequestConsumer()

    def test_get_result_if_bad_query(self):
        # should return none if no query
        self.assertIsNone(self.consumer.get_result({}))

        # should return none if unrecognized query
        self.assertIsNone(self.consumer.get_result({'query': 'idk_what_this_means'}))

    @patch('listenbrainz_spark.hdfs_connection.init_hdfs', MagicMock())
    @patch('listenbrainz_spark.query_map.get_query_handler')
    def test_get_result_if_query_recognized(self, mock_get_query_handler):
        # should call the returned function if query is recognized
        # create the mock query handler
        mock_query_handler = MagicMock()
        mock_query_handler.return_value = {'result': 'ok'}

        # make the get_query_handler function return the mock query handler
        mock_get_query_handler.return_value = mock_query_handler

        # assert that we get the correct result
        self.assertEqual(self.consumer.get_result({'query': 'i_know_what_this_means'}), {'result': 'ok'})
        mock_get_query_handler.assert_called_once()
        mock_query_handler.assert_called_once()

    def test_publisher_confirms(self):
        self.consumer.init_rabbitmq_connection()
        self.assertTrue(self.consumer.connection.clone().transport_options["confirm_publish"])

    @patch.object(RequestConsumer, "producer")
    def test_rejected_publish_resets_producer(self, producer):
        connection = self.consumer._producer_connection = MagicMock()
        producer.publish.side_effect = PreconditionFailed()
        with self.assertRaises(PreconditionFailed):
            self.consumer.push_to_result_queue([{"type": "echo"}])
        connection.close.assert_called_once()
        self.assertIsNone(self.consumer._producer_connection)
