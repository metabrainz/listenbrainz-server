"""Publish one complete sitewide report per stat and range from the live daily counts."""
from datetime import datetime, timezone

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import sitewide_messages
from listenbrainz.clickhouse.query_worker.artist_evolution_activity import TIME_UNITS, TOP_ARTISTS, evolution_data
from listenbrainz.clickhouse.query_worker.listening_activity import listening_activity_calendar, listening_activity_data
from listenbrainz.clickhouse.query_worker.listens.aggregates import (
    DAYS, bulk_stats_client, recording_plays, temporary_table,
)
from listenbrainz.clickhouse.query_worker.sitewide_entities import RECORDING_RANKINGS, TOTALS_REPORTS
from listenbrainz.clickhouse.query_worker.top_entities import entity_range


def _listening_activity(client, stats_range, as_of):
    start, end, end_day, bucket, calendar = listening_activity_calendar(stats_range, as_of)
    cells = client.query(f"""
        SELECT {bucket} AS period, sum(listen_count)
          FROM {{hourly_listen_counts:Identifier}} WHERE {DAYS}
         GROUP BY period
    """, parameters={"start": start.date(), "end": end_day}).result_rows
    return {"from_ts": int(start.timestamp()), "to_ts": int(end.timestamp()),
            "data": listening_activity_data(calendar, cells)}


def _artist_evolution(client, source, params, label):
    # Rank by the total across all units, counting each credited name separately, without the entity cap.
    rows = client.query(f"""
        WITH units AS (
            SELECT unit, recording_mbid, sum(plays) AS listens FROM {source}
             WHERE recording_mbid IS NOT NULL GROUP BY recording_mbid, unit
        ), credited AS (
            SELECT unit, artist.artist_mbid AS mbid, artist.artist_credit_name AS name, sum(listens) AS total
              FROM units INNER JOIN recording_artist_cache USING (recording_mbid)
             ARRAY JOIN artists AS artist
             GROUP BY unit, mbid, name
        )
        SELECT toString(mbid) AS artist_mbid, name, groupArray((unit, total)) AS counts
          FROM credited
         GROUP BY mbid, name
         ORDER BY sum(total) DESC, name DESC, artist_mbid DESC
         LIMIT {TOP_ARTISTS}
         SETTINGS join_algorithm = 'full_sorting_merge'
    """, parameters=params).result_rows
    records = ((unit, mbid, name, n) for mbid, name, counts in rows for unit, n in counts)
    return {"data": evolution_data(records, label)}


CALENDAR_REPORTS = {"listening_activity": _listening_activity}
RECORDING_ACTIVITY = {"artist_evolution_activity": _artist_evolution}


def _selected(reports, stats):
    return [(name, report) for name, report in reports.items() if name in stats]


def _reports(client, stats, stats_range, params):
    for definition, reports in TOTALS_REPORTS:
        selected = _selected(reports, stats)
        if not selected:
            continue
        with temporary_table(client, "sitewide_totals", definition, params):
            for name, report in selected:
                yield name, report(client)

    rankings = _selected(RECORDING_RANKINGS, stats)
    activity = _selected(RECORDING_ACTIVITY, stats)
    if not rankings and not activity:
        return
    unit, label = TIME_UNITS[stats_range] if activity else ("0", None)
    # Evolution alone can combine users before looking up recording MBIDs.
    fields = "recording_mbid"
    if rankings:
        fields += ", track_name, artist_name, artist_mbids, release_name, release_mbid"
    with recording_plays(client, params, fields, unit=unit, per_user=bool(rankings)) as source:
        for name, report in rankings:
            yield name, report(client, source)
        for name, report in activity:
            yield name, report(client, source, params, label)


def sitewide_stats(stats_ranges=None, stats=None):
    ranges = ALLOWED_STATISTICS_RANGE if stats_ranges is None else stats_ranges
    stats = sitewide_messages.STATS if stats is None else stats
    if not ranges or any(r not in ALLOWED_STATISTICS_RANGE for r in ranges):
        raise ValueError(f"Invalid sitewide stats ranges: {ranges}")
    if not stats or any(stat not in sitewide_messages.STATS for stat in stats):
        raise ValueError(f"Invalid sitewide stats: {stats}")

    as_of = datetime.now(timezone.utc)
    with bulk_stats_client() as client:
        # Each full replacement is a new generation of the same CouchDB document. Order it by
        # start time in microseconds, independent of the ingestion counter restored with ClickHouse.
        epoch = client.command("SELECT toUnixTimestamp64Micro(now64(6))")
        for stats_range in dict.fromkeys(ranges):
            message = {"type": sitewide_messages.RESULT, "stats_range": stats_range, "epoch": epoch}
            for name, report in _selected(CALENDAR_REPORTS, stats):
                yield {**message, "stat": name, **report(client, stats_range, as_of)}
            start, end, query_end = entity_range(stats_range, as_of)
            params = {"start": start.date(), "end": query_end.date()}
            for stat, report in _reports(client, stats, stats_range, params):
                yield {**message, "stat": stat, "from_ts": int(start.timestamp()), "to_ts": int(end.timestamp()),
                       **report}
