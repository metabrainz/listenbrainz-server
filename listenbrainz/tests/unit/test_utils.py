# listenbrainz-server - Server for the ListenBrainz project.
#
# Copyright (C) 2017 MetaBrainz Foundation Inc.
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, write to the Free Software Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import logging
import unittest
import uuid

from listenbrainz.utils import ProgressLog
from listenbrainz.webserver import create_app
from listenbrainz.webserver.views.api_tools import is_valid_uuid, get_json_object
from listenbrainz.webserver.errors import APIBadRequest
from werkzeug.exceptions import UnsupportedMediaType


class ListenBrainzUtilsTestCase(unittest.TestCase):

    def setUp(self):
        self.app = create_app(debug=True) # create an app for config value access

    def test_get_json_object(self):
        with self.app.test_request_context(
            method="POST",
            data='{"a": 1}',
            content_type="application/json",
        ):
            self.assertEqual(get_json_object(), {"a": 1})

        invalid_bodies = (
            ("null", "Request body must be a JSON object."),
            ("[1]", "Request body must be a JSON object."),
            ("{", "Invalid JSON document submitted."),
            ("", "Invalid JSON document submitted."),
        )
        for body, expected_error in invalid_bodies:
            with self.subTest(body=body):
                with self.app.test_request_context(
                    method="POST",
                    data=body,
                    content_type="application/json",
                ):
                    with self.assertRaises(APIBadRequest) as cm:
                        get_json_object()
                    self.assertEqual(cm.exception.message, expected_error)

        with self.app.test_request_context(
            method="POST",
            data='{"a": 1}',
            content_type="text/plain",
        ):
            with self.assertRaises(UnsupportedMediaType):
                get_json_object()

    def test_valid_uuid(self):
        self.assertTrue(is_valid_uuid(str(uuid.uuid4())))
        self.assertFalse(is_valid_uuid('hjjkghjk'))
        self.assertFalse(is_valid_uuid(123))


class ProgressLogTestCase(unittest.TestCase):

    logger = logging.getLogger(__name__)

    def test_waits_for_the_interval(self):
        progress = ProgressLog(self.logger, "Worker", ("listens",), interval=3600)
        progress.add(listens=5)
        with self.assertNoLogs(self.logger):
            progress.maybe_log()

    def test_logs_counts_then_resets_and_reports_idle_intervals(self):
        progress = ProgressLog(self.logger, "Worker", ("listens", "rejected"), interval=0)
        progress.add(listens=5)
        progress.add(listens=2, rejected=1)
        with self.assertLogs(self.logger, logging.INFO) as logs:
            progress.maybe_log()
            progress.maybe_log()
        self.assertEqual([record.getMessage() for record in logs.records], [
            "Worker in the last 0s: listens=7, rejected=1",
            "Worker in the last 0s: listens=0, rejected=0",
        ])
