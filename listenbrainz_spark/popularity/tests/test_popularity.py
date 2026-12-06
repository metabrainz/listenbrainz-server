from datetime import datetime
from unittest.mock import patch

from pyspark.sql.types import ArrayType, StringType, StructField, StructType

import listenbrainz_spark
from listenbrainz_spark.popularity.listens import PopularityProvider, TopPerArtistPopularityProvider
from listenbrainz_spark.stats import run_query
from listenbrainz_spark.stats.incremental.range_selector import FromToRangeListenRangeSelector
from listenbrainz_spark.tests import SparkNewTestCase


class PopularityProviderTestCase(SparkNewTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        listens_schema = StructType([
            StructField("user_id", StringType(), False),
            StructField("release_mbid", StringType(), True),
            StructField("artist_credit_mbids", ArrayType(StringType()), True),
        ])
        listens_data = [
            # Multi-artist release group: 2 listens by 2 distinct users (case-insensitive release_mbid)
            ("user_1", "rel-1", ["artist-1", "artist-2"]),
            ("user_2", "REL-1", ["artist-1", "artist-2"]),
            # Same release group via a second release with empty artist_credit_mbids
            ("user_1", "rel-2", []),
            # Different release group: 1 listen by 1 user
            ("user_3", "rel-3", ["artist-3"]),
        ]
        listens_df = listenbrainz_spark.session.createDataFrame(listens_data, schema=listens_schema)
        listens_df.createOrReplaceTempView("test_popularity_listens")

        rel_cache_schema = StructType([
            StructField("release_mbid", StringType(), False),
            StructField("release_group_mbid", StringType(), False),
        ])
        rel_cache_data = [
            ("rel-1", "rg-1"),
            ("rel-2", "rg-1"),
            ("rel-3", "rg-2"),
        ]
        rel_cache_df = listenbrainz_spark.session.createDataFrame(rel_cache_data, schema=rel_cache_schema)
        rel_cache_df.createOrReplaceTempView("test_release_metadata_cache")

    @patch("listenbrainz_spark.popularity.listens.get_release_metadata_cache", return_value="test_release_metadata_cache")
    def test_release_group_popularity_aggregate_query(self, mock_cache):
        selector = FromToRangeListenRangeSelector(datetime(2024, 1, 1), datetime(2024, 1, 2))
        provider = PopularityProvider(selector, "release_group")

        query = provider.get_aggregate_query("test_popularity_listens")
        result_df = run_query(query)
        self.assertEqual(result_df.columns, ["release_group_mbid", "total_listen_count", "total_user_count"])

        rows = [row.asDict() for row in result_df.collect()]
        self.assertCountEqual(rows, [
            {"release_group_mbid": "rg-1", "total_listen_count": 3, "total_user_count": 2},
            {"release_group_mbid": "rg-2", "total_listen_count": 1, "total_user_count": 1},
        ])

    @patch("listenbrainz_spark.popularity.listens.get_release_metadata_cache", return_value="test_release_metadata_cache")
    def test_top_per_artist_release_group_aggregate_query(self, mock_cache):
        selector = FromToRangeListenRangeSelector(datetime(2024, 1, 1), datetime(2024, 1, 2))
        provider = TopPerArtistPopularityProvider(selector, "release_group")

        query = provider.get_aggregate_query("test_popularity_listens")
        result_df = run_query(query)
        self.assertEqual(
            result_df.columns,
            ["artist_mbid", "release_group_mbid", "total_listen_count", "total_user_count"],
        )

        rows = [row.asDict() for row in result_df.collect()]
        self.assertCountEqual(rows, [
            {"artist_mbid": "artist-1", "release_group_mbid": "rg-1", "total_listen_count": 2, "total_user_count": 2},
            {"artist_mbid": "artist-2", "release_group_mbid": "rg-1", "total_listen_count": 2, "total_user_count": 2},
            {"artist_mbid": "artist-3", "release_group_mbid": "rg-2", "total_listen_count": 1, "total_user_count": 1},
        ])
