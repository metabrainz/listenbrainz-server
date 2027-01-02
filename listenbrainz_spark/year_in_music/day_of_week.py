from listenbrainz_spark.stats import run_query
from listenbrainz_spark.year_in_music.utils import light_stat_messages, setup_listens_for_year


def get_day_of_week(year):
    setup_listens_for_year(year)
    query = """
        WITH listen_weekday AS (
              SELECT user_id
                   , date_format(listened_at, 'EEEE') AS weekday
                   , count(*) AS listen_count
                FROM listens_of_year
            GROUP BY user_id
                   , weekday
        ), top_listen_weekday AS (
              SELECT user_id
                   , weekday
                   , listen_count
                   , row_number() OVER(PARTITION BY user_id ORDER BY listen_count DESC) AS row_number
                FROM listen_weekday
        )
        SELECT user_id, weekday AS value
          FROM top_listen_weekday
         WHERE row_number = 1
    """
    rows = run_query(query).toLocalIterator()
    yield from light_stat_messages("year_in_music_day_of_week", year, rows)
