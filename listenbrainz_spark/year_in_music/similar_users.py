from datetime import date, datetime, time

from more_itertools import chunked

from listenbrainz_spark.recommendations.recording.create_dataframes import calculate_dataframes
from listenbrainz_spark.similarity.user import USERS_PER_MESSAGE, get_similar_users_df


def get_similar_users(year):
    from_date = datetime(year, 1, 1)
    to_date = datetime.combine(date(year, 12, 31), time.max)
    calculate_dataframes(from_date, to_date, "similar_users", 50)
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
