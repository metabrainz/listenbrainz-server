""" One listen per (user_id, listened_at, recording_msid).

That is the listen store's unique key. Spark keeps full dumps and incremental
dumps as separate parquet datasets and incremental stats add the two aggregates.
Appending an incremental dump is not idempotent, so a retried import of a bulk
history (old listened_at, new created) is stored twice and the annual counts
double. The same listen can also sit in both datasets when an incremental dump
overlaps the full dump that the partial aggregate was built from.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from pyspark.sql import DataFrame, Window, functions


_LISTEN_KEY = ["user_id", "listened_at", "recording_msid"]


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def deduplicate_listens(listens_df: DataFrame) -> DataFrame:
    """ Keep the newest submission of each listen. """
    window = Window.partitionBy(*_LISTEN_KEY).orderBy(functions.col("created").desc())
    return listens_df \
        .withColumn("_listen_rank", functions.row_number().over(window)) \
        .where(functions.col("_listen_rank") == 1) \
        .drop("_listen_rank")


def exclude_listens_covered_by_full_dump(listens_df: DataFrame,
                                         full_dump_max_created: Optional[datetime]) -> DataFrame:
    """ Drop incremental listens already included in the full-dump aggregate.

    Full-dump listens have created at or before the newest created time stored
    for that dump. A created time far in the future is ignored: one bad row
    would otherwise hide every later incremental listen.
    """
    if full_dump_max_created is None:
        return listens_df
    cutoff = _naive_utc(full_dump_max_created)
    now = _naive_utc(datetime.now(timezone.utc))
    if cutoff > now + timedelta(days=2):
        return listens_df
    return listens_df.where(functions.col("created") > functions.lit(cutoff))


def listens_for_incremental_stats(listens_df: DataFrame,
                                  full_dump_max_created: Optional[datetime]) -> DataFrame:
    """ Incremental listens that are not already counted in the partial aggregate. """
    listens_df = exclude_listens_covered_by_full_dump(listens_df, full_dump_max_created)
    return deduplicate_listens(listens_df)


def new_incremental_listens(incoming: DataFrame, existing: Optional[DataFrame]) -> DataFrame:
    """ Listens from an incremental dump that are not already stored.

    existing is the incremental dataset already on HDFS, or None when this is
    the first incremental dump at this location.
    """
    incoming = deduplicate_listens(incoming)
    if existing is None:
        return incoming
    stored_keys = existing.select(*_LISTEN_KEY).dropDuplicates()
    return incoming.join(stored_keys, _LISTEN_KEY, "left_anti")
