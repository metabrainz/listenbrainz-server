import unittest
from datetime import datetime
from unittest.mock import patch

from listenbrainz_spark.listens.data import get_base_listens_df, get_months_in_range


class ListensDataTestCase(unittest.TestCase):

    def test_get_months_in_range_within_month(self):
        self.assertEqual([(2026, 12)], get_months_in_range(datetime(2026, 12, 1), datetime(2026, 12, 8)))

    def test_get_months_in_range_week_spanning_months(self):
        self.assertEqual(
            [(2026, 11), (2026, 12)],
            get_months_in_range(datetime(2026, 11, 30), datetime(2026, 12, 7))
        )

    def test_get_months_in_range_start_after_end_of_next_month(self):
        self.assertEqual(
            [(2026, 1), (2026, 2), (2026, 3)],
            get_months_in_range(datetime(2026, 1, 31), datetime(2026, 3, 1))
        )

    def test_get_months_in_range_across_years(self):
        self.assertEqual(
            [(2026, 12), (2027, 1)],
            get_months_in_range(datetime(2026, 12, 28), datetime(2027, 1, 4))
        )

    @patch("listenbrainz_spark.session")
    def test_get_base_listens_df_selects_all_months(self, mock_session):
        get_base_listens_df("/listens/base", datetime(2026, 11, 30), datetime(2026, 12, 7))
        query = mock_session.sql.call_args.args[0]
        self.assertIn("year = 2026 AND month = 11", query)
        self.assertIn("year = 2026 AND month = 12", query)
