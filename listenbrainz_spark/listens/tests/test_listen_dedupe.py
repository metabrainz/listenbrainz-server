from datetime import datetime

from pyspark.sql import functions
from pyspark.sql.types import IntegerType, StringType, StructField, StructType, TimestampType

import listenbrainz_spark
from listenbrainz_spark.listens.dedupe import listens_for_incremental_stats, new_incremental_listens
from listenbrainz_spark.tests import SparkNewTestCase


class ListenDedupTest(SparkNewTestCase):

    def _listens(self, rows):
        schema = StructType([
            StructField("listened_at", TimestampType(), False),
            StructField("created", TimestampType(), False),
            StructField("user_id", IntegerType(), False),
            StructField("recording_msid", StringType(), False),
            StructField("recording_name", StringType(), False),
        ])
        return listenbrainz_spark.session.createDataFrame(rows, schema)

    def _annual_counts(self, df):
        # Same aggregation as listening-activity stats: one bucket per year.
        rows = df.groupBy(functions.date_format("listened_at", "y").alias("time_range")) \
            .agg(functions.count("listened_at").alias("listen_count")) \
            .collect()
        return {row.time_range: row.listen_count for row in rows}

    def test_bulk_import_is_not_counted_twice_in_annual_stats(self):
        """ LB-2055: a backdated import must not double a year bucket.

        Imported listens have an old listened_at and a created time after the
        full dump. A retried incremental import stores each of them twice, and
        the incremental dataset can also repeat a listen the full dump already
        counted. The partial aggregate counts that listen once; the incremental
        aggregate must add only the new listen, once.
        """
        full_dump_max_created = datetime(2026, 10, 15, 12, 0, 0)
        covered = (datetime(2021, 3, 1), datetime(2026, 10, 1), 7, "msid-covered", "Already dumped")
        imported = (datetime(2021, 5, 1), datetime(2026, 11, 2), 7, "msid-imported", "From Deezer")
        later = (datetime(2024, 1, 4), datetime(2026, 11, 3), 7, "msid-later", "New scrobble")
        incremental = self._listens([covered, imported, imported, later])

        prepared = listens_for_incremental_stats(incremental, full_dump_max_created)
        partial_counts = {"2021": 1}
        incremental_counts = self._annual_counts(prepared)

        self.assertEqual(incremental_counts, {"2021": 1, "2024": 1})
        self.assertEqual(partial_counts["2021"] + incremental_counts["2021"], 2)
        kept = {row.recording_msid: row.recording_name for row in prepared.collect()}
        self.assertEqual(kept["msid-imported"], "From Deezer")
        self.assertNotIn("msid-covered", kept)

    def test_reimporting_an_incremental_dump_adds_nothing(self):
        imported = (datetime(2021, 5, 1), datetime(2026, 11, 2), 7, "msid-imported", "From Deezer")
        fresh = (datetime(2024, 1, 4), datetime(2026, 11, 3), 7, "msid-later", "New scrobble")
        stored = self._listens([imported, imported])
        incoming = self._listens([imported, imported, fresh])

        added = new_incremental_listens(incoming, stored).collect()
        self.assertEqual([row.recording_msid for row in added], ["msid-later"])

    def test_keeps_newest_submission_of_a_listen(self):
        older = (datetime(2021, 5, 1), datetime(2026, 11, 1), 7, "msid-imported", "Old Title")
        newer = (datetime(2021, 5, 1), datetime(2026, 11, 2), 7, "msid-imported", "New Title")
        prepared = listens_for_incremental_stats(self._listens([older, newer]), None)
        rows = prepared.collect()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].recording_name, "New Title")
