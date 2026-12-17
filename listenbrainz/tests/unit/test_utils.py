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

import unittest
import uuid

from listenbrainz.webserver import create_app
from listenbrainz.webserver.errors import APIBadRequest, ListenValidationError
from listenbrainz.webserver.views.api_tools import is_valid_uuid, validate_duration_field, _parse_datetime_arg


class ListenBrainzUtilsTestCase(unittest.TestCase):

    def setUp(self):
        self.app = create_app(debug=True) # create an app for config value access

    def test_valid_uuid(self):
        self.assertTrue(is_valid_uuid(str(uuid.uuid4())))
        self.assertFalse(is_valid_uuid('hjjkghjk'))
        self.assertFalse(is_valid_uuid(123))

    def test_validate_duration_field_rejects_infinite_values(self):
        """Infinite durations must be a validation error, not an OverflowError (HTTP 500)"""
        for duration in ["inf", "-inf", "1e400", float("inf")]:
            listen = {"track_metadata": {"additional_info": {"duration": duration}}}
            with self.assertRaises(ListenValidationError):
                validate_duration_field(listen, "duration", 2073600)

    def test_parse_datetime_arg_rejects_out_of_range_timestamp(self):
        """Timestamps too large for the platform must be a bad request, not an OverflowError (HTTP 500)"""
        for value in ["99999999999999999999", "-99999999999999999999"]:
            with self.app.test_request_context(query_string={"max_ts": value}):
                with self.assertRaises(APIBadRequest):
                    _parse_datetime_arg("max_ts")
