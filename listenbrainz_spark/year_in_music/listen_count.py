from listenbrainz_spark.stats import run_query
from listenbrainz_spark.year_in_music.utils import light_stat_messages, setup_listens_for_year


def get_listen_count(year):
    setup_listens_for_year(year)
    rows = run_query(_get_yearly_listen_counts()).toLocalIterator()
    yield from light_stat_messages("year_in_music_listen_count", year, rows)


def _get_yearly_listen_counts():
    return """
        SELECT user_id
             , count(listened_at) AS value
          FROM listens_of_year
      GROUP BY user_id
    """
