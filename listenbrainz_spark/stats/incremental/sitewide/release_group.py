from typing import List

from listenbrainz_spark.postgres.release import get_release_metadata_cache
from listenbrainz_spark.postgres.release_group import get_release_group_metadata_cache
from listenbrainz_spark.stats.incremental.sitewide.entity import SitewideEntityStatsQueryProvider


class ReleaseGroupSitewideEntity(SitewideEntityStatsQueryProvider):
    """ See base class QueryProvider for details. """

    @property
    def entity(self):
        return "release_groups"

    def get_aggregate_query(self, table):
        rel_cache_table = get_release_metadata_cache()
        rg_cache_table = get_release_group_metadata_cache()
        return f"""
        WITH gather_release_group_data AS (
            SELECT l.user_id
                 , rg.release_group_mbid
                 -- this is intentional as we don't have a release group name field in listen submission json
                 -- and for the purposes of this stat, they'd usually be the same.
                 , COALESCE(rg.title, l.release_name) AS release_group_name
                 , COALESCE(rg.artist_credit_name, l.artist_name) AS release_group_artist_name
                 , COALESCE(rg.artist_credit_mbids, l.artist_credit_mbids) AS artist_credit_mbids
                 , rg.caa_id
                 , rg.caa_release_mbid
              FROM {table} l
         LEFT JOIN {rel_cache_table} rel
                ON rel.release_mbid = l.release_mbid
         LEFT JOIN {rg_cache_table} rg
                ON rg.release_group_mbid = rel.release_group_mbid
        )
            SELECT user_id
                 , first(release_group_name) AS release_group_name
                 , release_group_mbid
                 , first(release_group_artist_name) AS release_group_artist_name
                 , artist_credit_mbids
                 , caa_id
                 , caa_release_mbid
                 , count(*) as listen_count
              FROM gather_release_group_data
             WHERE release_group_name != ''
               AND release_group_name IS NOT NULL
          GROUP BY user_id
                 , lower(release_group_name)
                 , release_group_mbid
                 , lower(release_group_artist_name)
                 , artist_credit_mbids
                 , caa_id
                 , caa_release_mbid
        """

    def get_combine_aggregates_query(self, existing_aggregate, incremental_aggregate):
        return f"""
            WITH intermediate_table AS (
                SELECT user_id
                     , release_group_name
                     , release_group_mbid
                     , release_group_artist_name
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
                     , listen_count
                  FROM {existing_aggregate}
                 UNION ALL
                SELECT user_id
                     , release_group_name
                     , release_group_mbid
                     , release_group_artist_name
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
                     , listen_count
                  FROM {incremental_aggregate}
            )
                SELECT user_id
                     , first(release_group_name) AS release_group_name
                     , release_group_mbid
                     , first(release_group_artist_name) AS release_group_artist_name
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
                     , sum(listen_count) as listen_count
                  FROM intermediate_table
              GROUP BY user_id
                     , lower(release_group_name)
                     , release_group_mbid
                     , lower(release_group_artist_name)
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
        """

    def get_stats_query(self, final_aggregate):
        user_listen_count_limit = self.get_listen_count_limit()
        return f"""
            WITH capped_counts AS (
                SELECT user_id
                     , release_group_name
                     , release_group_mbid
                     , release_group_artist_name
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
                     , LEAST(listen_count, {user_listen_count_limit}) as listen_count
                  FROM {final_aggregate}
            ), aggregated_stats AS (
                SELECT first(release_group_name) AS release_group_name
                     , release_group_mbid
                     , first(release_group_artist_name) AS artist_name
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
                     , sum(listen_count) as listen_count
                  FROM capped_counts
              GROUP BY lower(release_group_name)
                     , release_group_mbid
                     , lower(release_group_artist_name)
                     , artist_credit_mbids
                     , caa_id
                     , caa_release_mbid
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
                                  , release_group_name
                                  , release_group_mbid
                                  , artist_name
                                  , coalesce(artist_credit_mbids, array()) AS artist_mbids
                                  , caa_id
                                  , caa_release_mbid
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
                 , release_group_name AS entity_name
                 , release_group_mbid AS entity_mbid
                 , release_group_artist_name AS artist_name
                 , CAST(NULL AS STRING) AS release_name
                 , sha2(to_json(
                       named_struct(
                           'release_group_name', lower(release_group_name),
                           'release_group_mbid', release_group_mbid,
                           'release_group_artist_name', lower(release_group_artist_name),
                           'artist_credit_mbids', artist_credit_mbids,
                           'caa_id', caa_id,
                           'caa_release_mbid', caa_release_mbid
                       ),
                       map('ignoreNullFields', 'false')
                   ), 256) AS entity_key
                 , listen_count
              FROM {final_aggregate}
             WHERE listen_count > {user_listen_count_limit}
        """
