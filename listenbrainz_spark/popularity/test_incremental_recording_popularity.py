from datetime import datetime
from unittest import TestCase

from pyspark.sql import SparkSession

from listenbrainz_spark.popularity.listens import TopPerArtistPopularityProvider
from listenbrainz_spark.stats.incremental.range_selector import FromToRangeListenRangeSelector


class IncrementalRecordingPopularityTest(TestCase):
    def test_changed_recording_matches_each_credited_artist_once(self):
        spark = SparkSession.builder.master("local[1]").getOrCreate()
        self.addCleanup(spark.stop)
        cutoff = datetime(2026, 1, 2)
        selector = FromToRangeListenRangeSelector(datetime(2026, 1, 1), cutoff)
        provider = TopPerArtistPopularityProvider(selector, "recording")
        spark.createDataFrame(
            [("abc", "def", 4), ("bcd", "def", 2), ("abc", "fff", 7)],
            "artist_mbid string, recording_mbid string, total_listen_count long",
        ).createOrReplaceTempView("existing_recording_counts")
        spark.createDataFrame(
            [
                (["ABC", "BCD", "ABC"], "DEF", cutoff),
                (["ABC"], "FFF", datetime(2026, 1, 1)),
            ],
            "artist_credit_mbids array<string>, recording_mbid string, created timestamp",
        ).createOrReplaceTempView("incremental_listens")

        query = provider.get_filter_aggregate_query(
            "existing_recording_counts", "incremental_listens", cutoff
        )
        self.assertCountEqual(
            [tuple(row) for row in spark.sql(query).collect()],
            [("abc", "def", 4), ("bcd", "def", 2)],
        )
