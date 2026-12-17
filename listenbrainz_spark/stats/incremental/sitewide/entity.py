import abc
import logging
import uuid
from datetime import datetime
from typing import Iterator, Dict, Optional, List, Any

from pydantic import ValidationError
from pyspark.sql import DataFrame

from data.model.user_artist_stat import ArtistRecord
from data.model.user_recording_stat import RecordingRecord
from data.model.user_release_group_stat import ReleaseGroupRecord
from data.model.user_release_stat import ReleaseRecord
from listenbrainz_spark.path import LISTENBRAINZ_SITEWIDE_STATS_DIRECTORY

from listenbrainz_spark.stats.incremental.message_creator import SitewideStatsMessageCreator
from listenbrainz_spark.stats.incremental.query_provider import QueryProvider
from listenbrainz_spark.stats.incremental.range_selector import ListenRangeSelector

logger = logging.getLogger(__name__)

entity_model_map = {
    "artists": ArtistRecord,
    "releases": ReleaseRecord,
    "recordings": RecordingRecord,
    "release_groups": ReleaseGroupRecord,
}


class SitewideStatsQueryProvider(QueryProvider, abc.ABC):
    """ See base class QueryProvider for details. """

    def get_base_path(self) -> str:
        return LISTENBRAINZ_SITEWIDE_STATS_DIRECTORY

    def get_table_prefix(self) -> str:
        return f"sitewide_{self.entity}_{self.stats_range}"

    def get_filter_aggregate_query(self, existing_aggregate: str, incremental_aggregate: str,
                                   existed_created: Optional[datetime]) -> str:
        return f"SELECT * FROM {existing_aggregate}"


class SitewideEntityStatsQueryProvider(SitewideStatsQueryProvider, abc.ABC):
    """ See base class QueryProvider for details. """

    def __init__(self, selector: ListenRangeSelector, top_entity_limit: int):
        super().__init__(selector)
        self.top_entity_limit = top_entity_limit

    def get_existing_aggregate_path(self) -> str:
        """ Returns the HDFS path for existing aggregate data (v2 schema with user_id). """
        return f"{self.get_base_path()}/aggregates_v2/{self.entity}/{self.stats_range}"

    def get_bookkeeping_path(self) -> str:
        """ Returns the HDFS path for bookkeeping metadata directory (v2). """
        return f"{self.get_base_path()}/bookkeeping_v2/{self.entity}/{self.stats_range}"

    def get_listen_count_limit(self) -> int:
        """ Return the per user per entity listen count above which it should
        be capped. The rationale is to avoid a single user's listens from
        over-influencing the sitewide stats.

        For instance: if the limit for yearly recordings count is 500 and a user
        listens to a particular recording for 10000 times, it will be counted as
        500 for calculating the stat.
        """
        return 500

    @abc.abstractmethod
    def get_excessive_listens_query(self, final_aggregate: str) -> str:
        """ Return query to extract raw per-user listens exceeding get_listen_count_limit(). """
        raise NotImplementedError()


class SitewideEntityStatsMessageCreator(SitewideStatsMessageCreator):

    def __init__(self, entity, selector):
        super().__init__(entity, "sitewide_entity", selector)

    def create_messages(self, results: DataFrame, only_inc: bool) -> Iterator[Dict]:
        message = {
            "type": self.message_type,
            "stats_range": self.stats_range,
            "from_ts": int(self.from_date.timestamp()),
            "to_ts": int(self.to_date.timestamp()),
            "entity": self.entity,
        }
        entry = results.collect()[0].asDict(recursive=True)
        stats = entry["stats"]
        count = entry["total_count"]

        entity_list = []
        for item in stats:
            try:
                entity_model_map[self.entity](**item)
                entity_list.append(item)
            except ValidationError:
                logger.error("Invalid entry in entity stats", exc_info=True)
                count -= 1

        message["count"] = count
        message["data"] = entity_list

        yield message


def create_excessive_listens_messages(
    entity: str,
    stats_range: str,
    results: DataFrame,
    chunk_size: int = 500,
    run_id: Optional[str] = None
) -> Iterator[Dict[str, Any]]:
    """Generate start/chunk/end messages for excessive listens."""
    if run_id is None:
        run_id = str(uuid.uuid4())

    rows = results.collect()
    total_records = len(rows)

    yield {
        "type": "excessive_listens_start",
        "run_id": run_id,
        "entity_type": entity,
        "stats_range": stats_range,
        "total_records": total_records,
    }

    for i in range(0, total_records, chunk_size):
        chunk_slice = rows[i:i + chunk_size]
        chunk_data = []
        for r in chunk_slice:
            r_dict = r.asDict()
            chunk_data.append({
                "user_id": r_dict["user_id"],
                "entity_type": entity,
                "stats_range": stats_range,
                "entity_key": r_dict["entity_key"],
                "entity_name": r_dict["entity_name"],
                "entity_mbid": str(r_dict["entity_mbid"]) if r_dict.get("entity_mbid") else None,
                "artist_name": r_dict.get("artist_name"),
                "release_name": r_dict.get("release_name"),
                "listen_count": r_dict["listen_count"],
                "threshold": 500,
            })
        yield {
            "type": "excessive_listens",
            "run_id": run_id,
            "entity_type": entity,
            "stats_range": stats_range,
            "data": chunk_data,
        }

    yield {
        "type": "excessive_listens_end",
        "run_id": run_id,
        "entity_type": entity,
        "stats_range": stats_range,
        "total_records": total_records,
    }

