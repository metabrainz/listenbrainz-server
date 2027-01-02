from more_itertools import chunked

from listenbrainz_spark.stats import run_query
from listenbrainz_spark.stats.incremental.user.artist import get_artist_listens_query
from listenbrainz_spark.year_in_music.utils import setup_listens_for_year

USERS_PER_MESSAGE = 50


def get_artist_evolution_activity(year):
    setup_listens_for_year(year)

    rows = run_query(_get_artist_evolution_query()).toLocalIterator()
    for entries in chunked(rows, USERS_PER_MESSAGE):
        yield {
            "type": "year_in_music_artist_evolution_activity",
            "year": year,
            "data": [entry.asDict(recursive=True) for entry in entries]
        }


def _get_artist_evolution_query():
    return f"""
        WITH listens_with_mb_data AS (
            {get_artist_listens_query("listens_of_year")}
        ), artist_listens AS (
            SELECT user_id
                 , date_format(listened_at, 'MMMM') AS time_unit
                 , artist_mbid
                 , first(artist_name) AS artist_name
                 , COUNT(*) AS listen_count
              FROM listens_with_mb_data
             WHERE artist_mbid IS NOT NULL
          GROUP BY user_id
                 , date_format(listened_at, 'MMMM')
                 , artist_mbid
                 , lower(artist_name)
        )
        SELECT user_id
             , sort_array(
                  collect_list(
                       struct(
                              time_unit
                            , artist_mbid
                            , artist_name
                            , listen_count
                       )
                   ), false
               ) AS data
          FROM artist_listens
      GROUP BY user_id
    """
