from listenbrainz_spark.stats import run_query
from listenbrainz_spark.year_in_music.utils import light_stat_messages, setup_listens_for_year


def get_new_artists_discovered_count(year):
    """ Count the number of artists a user has listened to for the first time in the given year. """
    setup_listens_for_year(year, "artists_discovery_listens", include_history=True)

    rows = run_query(_get_new_discovered_artists_count(year)).toLocalIterator()
    yield from light_stat_messages("year_in_music_new_artists_discovered_count", year, rows)


def _get_new_discovered_artists_count(year):
    # for A ft. B, both A and B will be counted separately.
    return f"""
          WITH separate_artists AS (
            SELECT user_id
                 , listened_at
                 , explode(artist_credit_mbids) AS artist_mbid
              FROM artists_discovery_listens
         ), discovered_artists AS (
            SELECT user_id
                 , artist_mbid
              FROM separate_artists
          GROUP BY user_id
                 , artist_mbid
            HAVING date_part('YEAR', min(listened_at)) = {year}
        )
            SELECT user_id
                 , count(artist_mbid) AS value
              FROM discovered_artists
          GROUP BY user_id
    """
