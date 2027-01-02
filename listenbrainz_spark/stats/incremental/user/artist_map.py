from typing import List

from listenbrainz_spark.postgres.artist import get_artist_country_cache
from listenbrainz_spark.stats.incremental.range_selector import ListenRangeSelector
from listenbrainz_spark.stats.incremental.user.artist import ArtistUserEntity
from listenbrainz_spark.stats.incremental.user.entity import UserEntityStatsMessageCreator


class ArtistMapUserEntity(ArtistUserEntity):
    """ See base class QueryProvider for details. """

    def __init__(self, selector: ListenRangeSelector, top_entity_limit: int):
        super().__init__(selector=selector, top_entity_limit=top_entity_limit)

    def get_stats_query(self, final_aggregate):
        cache_table = get_artist_country_cache()
        return f"""
            WITH ranked_stats AS (
                {self.get_ranked_artists_query(final_aggregate)}
            ), ranked_countries AS (
                SELECT user_id
                     , country_code AS country
                     , count(*) as artist_count
                     , sum(listen_count) as listen_count
                     , sort_array(
                            collect_list(
                                struct(
                                    listen_count
                                  , rs.artist_name
                                  , rs.artist_mbid
                                )
                            )
                            , false
                       ) as artists
                  FROM ranked_stats rs
                  JOIN {cache_table}
                 USING (artist_mbid)
                 WHERE rank <= {self.top_entity_limit}
                   AND country_code IS NOT NULL
              GROUP BY user_id
                     , country_code
            )
                SELECT user_id
                     , sort_array(
                            collect_list(
                                struct(
                                    artist_count
                                  , listen_count
                                  , country
                                  , artists
                                )
                            )
                            , false
                       ) AS data
                  FROM ranked_countries
              GROUP BY user_id
        """


class ArtistMapStatsMessageCreator(UserEntityStatsMessageCreator):

    def parse_row(self, row):
        return row
