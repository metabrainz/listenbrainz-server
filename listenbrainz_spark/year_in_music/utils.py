import json
from datetime import datetime, date, time

from more_itertools import chunked
from pyspark.sql import DataFrame

from listenbrainz_spark.constants import LAST_FM_FOUNDING_YEAR
from listenbrainz_spark.listens.data import get_listens_from_dump

LIGHT_STAT_USERS_PER_MESSAGE = 10_000


def get_yim_date_range(year: int, *, include_history: bool = False) -> tuple[datetime, datetime]:
    """Discovery stats need earlier listens to identify first plays. All stats end at year-end."""
    start = datetime(LAST_FM_FOUNDING_YEAR if include_history else year, 1, 1)
    return start, datetime.combine(date(year, 12, 31), time.max)


def get_yim_listens(start: datetime, end: datetime) -> DataFrame:
    """YIM jobs compute complete results in one pass, including listens since the full dump."""
    return get_listens_from_dump(start, end, include_incremental=True, remove_deleted=True)


def setup_listens_for_year(year: int, table: str = "listens_of_year", *, include_history: bool = False):
    start, end = get_yim_date_range(year, include_history=include_history)
    get_yim_listens(start, end).createOrReplaceTempView(table)


def light_stat_messages(message_type, year, rows):
    """Send one value per user as the JSON map expected by insert_light."""
    for entries in chunked(rows, LIGHT_STAT_USERS_PER_MESSAGE):
        yield {
            "type": message_type,
            "year": year,
            "data": json.dumps({row.user_id: row.value for row in entries})
        }
