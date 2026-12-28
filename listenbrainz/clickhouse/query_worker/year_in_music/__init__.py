"""Refresh a calendar year's reports in a single ClickHouse job."""

from datetime import datetime, timezone

from more_itertools import chunked

from listenbrainz.clickhouse import yim_messages as messages
from listenbrainz.clickhouse.query_worker.listens.aggregates import aggregate_client
from listenbrainz.clickhouse.query_worker.stats import BATCH_SIZE
from listenbrainz.clickhouse.query_worker.year_in_music import activity


class Year:
    """The UTC range and active users shared by the reports."""

    def __init__(self, client, year):
        self.client = client
        self.start = datetime(year, 1, 1, tzinfo=timezone.utc)
        self.end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        self.params = {"start": self.start.date(), "end": self.end.date(), "year": year}

    def rows(self, query):
        with self.client.query_rows_stream(query, parameters=self.params, query_formats={"UUID": "string"}) as rows:
            yield from rows


REPORTS = {
    "total_listen_count": activity.total_listen_count,
}


def year_in_music(year, stats=None):
    messages.validate_year(year)
    selected = list(REPORTS) if stats is None else list(dict.fromkeys(stats))
    if not selected or any(stat not in REPORTS for stat in selected):
        raise ValueError(f"Invalid Year in Music stats: {stats}")

    with aggregate_client() as client:
        client.command("""
            SET optimize_aggregation_in_order = 1, join_algorithm = 'auto',
                max_bytes_before_external_group_by = 4294967296, max_bytes_before_external_sort = 4294967296
        """)
        window = Year(client, year)
        yield {"year": year, "type": messages.START}
        for stat in selected:
            for batch in chunked(REPORTS[stat](window), BATCH_SIZE):
                yield {"year": year, "type": messages.BATCH, "stat": stat, "data": batch}
        yield {"year": year, "type": messages.END}
