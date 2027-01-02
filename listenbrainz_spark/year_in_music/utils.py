import json
from datetime import datetime, date, time

from more_itertools import chunked

from listenbrainz_spark.listens.data import get_listens_from_dump

LIGHT_STAT_USERS_PER_MESSAGE = 10_000


def setup_listens_for_year(year):
    start = datetime(year, 1, 1)
    end = datetime.combine(date(year, 12, 31), time.max)
    listens = get_listens_from_dump(start, end)
    listens.createOrReplaceTempView("listens_of_year")


def light_stat_messages(message_type, year, rows):
    """Send one value per user as the JSON map expected by insert_light."""
    for entries in chunked(rows, LIGHT_STAT_USERS_PER_MESSAGE):
        yield {
            "type": message_type,
            "year": year,
            "data": json.dumps({row.user_id: row.value for row in entries})
        }
