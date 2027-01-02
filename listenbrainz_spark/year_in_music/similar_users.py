from more_itertools import chunked

from listenbrainz_spark.recommendations.recording.create_dataframes import calculate_dataframes
from listenbrainz_spark.similarity.user import USERS_PER_MESSAGE, get_similar_users_df
from listenbrainz_spark.year_in_music.utils import get_yim_date_range, get_yim_listens


def prepare_similarity_data(year):
    """Build playcounts and return the same listens for the missed recordings playlist."""
    start, end = get_yim_date_range(year)
    return calculate_dataframes(start, end, "similar_users", 50, complete_listens_df=get_yim_listens(start, end))


def get_similar_users(year):
    prepare_similarity_data(year)
    similar_users_df = get_similar_users_df(25)

    for rows in chunked(similar_users_df.toLocalIterator(), USERS_PER_MESSAGE):
        yield {
            "type": "year_in_music_similar_users",
            "year": year,
            "data": {
                row.user_id: {
                    user.other_user_id: user.similarity
                    for user in row.similar_users
                }
                for row in rows
            }
        }
