import logging
from typing import Iterator

from listenbrainz_spark.stats import run_query
from listenbrainz_spark.stats.incremental.message_creator import MessageCreator
from listenbrainz_spark.stats.incremental.query_provider import QueryProvider
from listenbrainz_spark.year_in_music.utils import get_yim_listens

logger = logging.getLogger(__name__)


class YIMStatsEngine:

    def __init__(self, provider: QueryProvider, message_creator: MessageCreator):
        self.provider = provider
        self.message_creator = message_creator
        self.aggregate_table = None

    def run(self) -> Iterator[dict]:
        prefix = self.provider.get_table_prefix()

        table = f"{prefix}_listens"
        listens_df = get_yim_listens(self.provider.from_date, self.provider.to_date)
        if listens_df.isEmpty():
            logger.info("No listens found for Year in Music.")
            return
        listens_df.createOrReplaceTempView(table)

        aggregate_query = self.provider.get_aggregate_query(table)
        aggregate_df = run_query(aggregate_query)

        self.aggregate_table = f"{prefix}_aggregate"
        aggregate_df.createOrReplaceTempView(self.aggregate_table)

        results_query = self.provider.get_stats_query(self.aggregate_table)
        results = run_query(results_query)
        for message in self.message_creator.create_messages(results, only_inc=False):
            yield message

        return
