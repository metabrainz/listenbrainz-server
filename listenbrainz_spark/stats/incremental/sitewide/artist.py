from typing import List

from listenbrainz_spark.postgres.artist import get_artist_country_cache
from listenbrainz_spark.stats.incremental.sitewide.entity import SitewideEntityStatsQueryProvider


class AritstSitewideEntity(SitewideEntityStatsQueryProvider):

    @property
    def entity(self):
        return "artists"

    def get_aggregate_query(self, table):
        cache_table = get_artist_country_cache()
        return f"""
            WITH exploded_listens AS (
                SELECT user_id
                     , artist_name AS artist_credit_name
                     , explode_outer(artist_credit_mbids) AS artist_mbid
                 FROM {table}
            ), listens_with_mb_data as (
                SELECT user_id
                     , COALESCE(at.artist_name, el.artist_credit_name) AS artist_name
                     , el.artist_mbid
                  FROM exploded_listens el
             LEFT JOIN {cache_table} at
                    ON el.artist_mbid = at.artist_mbid
            )
                SELECT user_id
                     , first(artist_name) AS artist_name
                     , artist_mbid
                     , count(*) as listen_count
                  FROM listens_with_mb_data
              GROUP BY user_id
                     , lower(artist_name)
                     , artist_mbid
        """

    def get_combine_aggregates_query(self, existing_aggregate, incremental_aggregate):
        return f"""
            WITH intermediate_table AS (
                SELECT user_id
                     , artist_name
                     , artist_mbid
                     , listen_count
                  FROM {existing_aggregate}
                 UNION ALL
                SELECT user_id
                     , artist_name
                     , artist_mbid
                     , listen_count
                  FROM {incremental_aggregate}
            )
                SELECT user_id
                     , first(artist_name) AS artist_name
                     , artist_mbid
                     , sum(listen_count) as listen_count
                  FROM intermediate_table
              GROUP BY user_id
                     , lower(artist_name)
                     , artist_mbid
        """

    def get_stats_query(self, final_aggregate):
        user_listen_count_limit = self.get_listen_count_limit()
        return f"""
            WITH capped_user_counts AS (
                SELECT user_id
                     , artist_name
                     , artist_mbid
                     , LEAST(listen_count, {user_listen_count_limit}) as listen_count
                  FROM {final_aggregate}
            ), aggregated_stats AS (
                SELECT first(artist_name) AS artist_name
                     , artist_mbid
                     , sum(listen_count) as listen_count
                  FROM capped_user_counts
              GROUP BY lower(artist_name)
                     , artist_mbid
            ), entity_count AS (
                SELECT count(*) AS total_count
                  FROM aggregated_stats
            ), ordered_stats AS (
                SELECT *
                  FROM aggregated_stats
              ORDER BY listen_count DESC
                 LIMIT {self.top_entity_limit}
            ), grouped_stats AS (
                SELECT sort_array(
                            collect_list(
                                struct(
                                    listen_count
                                  , artist_name
                                  , artist_mbid
                                )
                            )
                            , false
                       ) AS stats
                  FROM ordered_stats
            )
                SELECT total_count
                     , stats
                  FROM grouped_stats
                  JOIN entity_count
                    ON TRUE
        """

    def get_excessive_listens_query(self, final_aggregate):
        user_listen_count_limit = self.get_listen_count_limit()
        return f"""
            SELECT user_id
                 , artist_name AS entity_name
                 , artist_mbid AS entity_mbid
                 , CAST(NULL AS STRING) AS artist_name
                 , CAST(NULL AS STRING) AS release_name
                 , sha2(to_json(
                       named_struct(
                           'artist_name', lower(artist_name),
                           'artist_mbid', artist_mbid
                       ),
                       map('ignoreNullFields', 'false')
                   ), 256) AS entity_key
                 , listen_count
              FROM {final_aggregate}
             WHERE listen_count > {user_listen_count_limit}
        """
