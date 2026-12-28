from listenbrainz.clickhouse.query_worker.listens.import_state import (
    CREATE_IMPORT_STATE, STATS_EPOCH, get_import_state, set_import_state, start_stats_epoch,
)
from listenbrainz.clickhouse.query_worker.tests import ClickHouseTestCase


class ImportStateTestCase(ClickHouseTestCase):
    NAME = "live_stats_recounted"

    def setUp(self):
        super().setUp()
        self.client.command(CREATE_IMPORT_STATE)

    def mark(self):
        return get_import_state(self.client, self.NAME)

    def test_last_write_wins(self):
        self.assertEqual(self.mark(), 0)
        set_import_state(self.client, self.NAME, 2600)
        self.assertEqual(self.mark(), 2600)
        # a value can move back
        set_import_state(self.client, self.NAME, 2590)
        self.assertEqual(self.mark(), 2590)

    def test_last_write_wins_over_a_row_with_a_later_version(self):
        # e.g. a row versioned by a clock that was ahead
        self.client.command(f"INSERT INTO import_state (name, last_id, version) VALUES ('{self.NAME}', 2600, 1000000000000000)")
        set_import_state(self.client, self.NAME, 2590)
        self.assertEqual(self.mark(), 2590)
        set_import_state(self.client, "other", 7)
        self.assertEqual(self.mark(), 2590)
        self.assertEqual(get_import_state(self.client, "other"), 7)

    def test_delayed_publisher_cannot_reopen_a_closed_epoch(self):
        # Keep one publisher's SELECT on the original snapshot while its INSERTs reach the live table.
        delayed = self.connection.connect(settings={"use_query_cache": 1, "query_cache_tag": self.connection.database})
        self.addCleanup(delayed.close)
        self.assertEqual(start_stats_epoch(delayed), 1)
        self.assertEqual(start_stats_epoch(self.client), 2)
        self.assertEqual(start_stats_epoch(delayed), 1)
        self.assertEqual(get_import_state(self.client, STATS_EPOCH), 2)
