""" One listen per (user_id, listened_at, recording_msid).

That is the listen store's unique key. Incremental dumps are appended, so
importing one again stores the same listens twice, and a listen can also sit
in both the full dump and the incremental dataset. Incremental stats add those
aggregates, which doubles the annual counts.
"""

from datetime import datetime
from typing import Optional

from pyspark.sql import DataFrame, Window, functions


_LISTEN_KEY = ["user_id", "listened_at", "recording_msid"]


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
    for that dump.
    """
    if full_dump_max_created is None:
        return listens_df
    return listens_df.where(functions.col("created") > functions.lit(full_dump_max_created))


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
