"""Publish full per-user stats or changes since the last publication for a range."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone

from more_itertools import chunked, peekable

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse.ingestion.stats import STORED_COUNTS
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import HOURLY_COUNTS
from listenbrainz.clickhouse.query_worker.listens.aggregates import aggregate_client
from listenbrainz.clickhouse.query_worker.listens.import_state import start_stats_epoch


BATCH_SIZE = 25
# Users whose stats one query computes. Each query pays a fixed cost to read the counts, so fewer, larger
# queries finish sooner.
USERS_PER_QUERY = 5000


@dataclass
class StatsRange:
    start: datetime
    end: datetime
    end_day: date  # Exclusive upper bound on the counts query.
    rows: Callable[[list[int] | None], Iterable[dict]]
    # Whether a user's rows depend only on their counts, so a publication of the same start that ends
    # earlier can be extended. The unchanged users then keep the earlier to_ts.
    extendable: bool = True


def _changed_users(client, previous_epoch, epoch, window):
    users = client.query("""
        SELECT DISTINCT user_id FROM {user_listen_ingestions:Identifier}
         WHERE epoch >= {after:UInt64} AND epoch < {through:UInt64}
           AND day >= {start:Date} AND day < {end:Date}
         ORDER BY user_id
    """, parameters={"after": previous_epoch, "through": epoch, "start": window.start.date(), "end": window.end_day})
    return [user_id for (user_id,) in users.result_rows]


def _extension_users(client, counts, start_day, end_day):
    """Find users with surviving counts on the added days or a pending history deletion."""
    # Day is part of the sorting key, so PREWHERE keeps all versions of each count together.
    # FINAL then discards superseded counts without merging the days outside the extension.
    users = client.query(f"""
        SELECT DISTINCT user_id FROM {STORED_COUNTS[counts.name]} FINAL
         PREWHERE day >= {{start:Date}} AND day < {{end:Date}}
         WHERE listen_count > 0
        UNION ALL
        SELECT user_id FROM listen_stat_pending_history
    """, parameters={"start": start_day, "end": end_day})
    return [user_id for (user_id,) in users.result_rows]


def _incremental_rows(window, users):
    for batch in chunked(users, USERS_PER_QUERY):
        missing = set(batch)
        for row in window.rows(batch):
            missing.remove(row["user_id"])
            yield row
        # Clear the user's stored report when their last count disappears.
        for user_id in sorted(missing):
            yield {"user_id": user_id, "removed": True}


def ensure_publications(client):
    client.command("""
        CREATE TABLE IF NOT EXISTS stats_publications (
            stat LowCardinality(String), stats_range LowCardinality(String), source Array(String),
            from_ts Int64, to_ts Int64, end_day Date, epoch UInt64, run_id String, published Bool,
            max_created_us Nullable(Int64),
            version UInt64 MATERIALIZED epoch * 2 + toUInt8(published)
        ) ENGINE = ReplacingMergeTree(version) ORDER BY (stat, stats_range)
    """)
    client.command("ALTER TABLE stats_publications ADD COLUMN IF NOT EXISTS max_created_us Nullable(Int64)")


def _save_progress(client, progress, published):
    client.command("""
        INSERT INTO stats_publications (stat, stats_range, source, from_ts, to_ts, end_day, epoch, run_id, published)
        VALUES ({stat:String}, {range:String}, {source:Array(String)}, {from_ts:Int64}, {to_ts:Int64}, {end_day:Date},
                {epoch:UInt64}, {run_id:String}, {published:Bool})
    """, parameters={**progress, "published": published}, settings={"async_insert": 0})


def _pending_ranges(client, stat, counts, ranges, plan, source, epoch, generation, incremental):
    """Yield ranges with work, using None for the user list on a bulk refresh."""
    for stats_range in dict.fromkeys(ranges):
        window = plan(stats_range)
        progress = {"stat": stat, "range": stats_range, "source": source, "from_ts": int(window.start.timestamp()),
                    "to_ts": int(window.end.timestamp()), "end_day": window.end_day, "epoch": epoch,
                    "run_id": generation}
        users = None
        if incremental:
            # An ongoing range ends after its last counted day, so its publication can be extended by the
            # days since. all_time also moves its to_ts each day.
            end = "to_ts <= {to_ts:Int64}" if window.extendable else "to_ts = {to_ts:Int64}"
            previous = client.query(f"""
                SELECT epoch, run_id, end_day FROM stats_publications FINAL
                 WHERE stat = {{stat:String}} AND stats_range = {{range:String}} AND published
                   AND source = {{source:Array(String)}} AND from_ts = {{from_ts:Int64}}
                   AND {end} AND end_day <= {{end_day:Date}}
            """, parameters=progress).result_rows
            if previous:
                # The stat and range are the table's key, so at most one row survives FINAL.
                (previous_epoch, progress["run_id"], previous_end), = previous
                users = _changed_users(client, previous_epoch, epoch, window)
                if previous_end < window.end_day:
                    # The new days may already have been counted. Pending history deletions hide
                    # a user's counts even before maintenance records the change.
                    added = _extension_users(client, counts, previous_end, window.end_day)
                    users = sorted(set(users).union(added))
                if not users:
                    _save_progress(client, progress, published=True)
                    continue
        yield window, users, progress


def _range_messages(window, users, progress):
    stat = progress["stat"]
    message = {"stats_range": progress["range"], "run_id": progress["run_id"]}
    batch_message = {**message, "type": f"clk_{stat}", "epoch": progress["epoch"],
                     "from_ts": progress["from_ts"], "to_ts": progress["to_ts"]}
    if users is not None:
        for batch in chunked(_incremental_rows(window, users), BATCH_SIZE):
            yield {**batch_message, "incremental": True, "data": batch}
        return

    yield from bulk_messages(batch_message, window.rows(None), BATCH_SIZE)


def bulk_messages(batch_message, rows, batch_size):
    """Replace a complete range, including when it no longer has any documents."""
    message = {"stats_range": batch_message["stats_range"], "run_id": batch_message["run_id"]}
    yield {**message, "type": f"{batch_message['type']}_start"}
    for batch in chunked(rows, batch_size):
        yield {**batch_message, "data": batch}
    yield {**message, "type": f"{batch_message['type']}_end"}


def refresh_stats(stat, stats_ranges, counts, prepare_ranges, incremental):
    ranges = ALLOWED_STATISTICS_RANGE if stats_ranges is None else stats_ranges
    if not ranges or any(r not in ALLOWED_STATISTICS_RANGE for r in ranges):
        raise ValueError(f"Invalid {stat} ranges: {ranges}")
    as_of = datetime.now(timezone.utc)
    with aggregate_client() as client:
        ensure_publications(client)
        # New listen changes belong to the next incremental refresh.
        epoch = start_stats_epoch(client)
        generation = f"{as_of:%Y%m%d%H%M%S%f}-{epoch:020d}"
        source = client.query(f"""
            SELECT toString(uuid) FROM system.tables WHERE database = currentDatabase()
               AND name IN ({{{counts.name}:String}}, {{user_listen_ingestions:String}}) ORDER BY name
        """).result_rows
        source = [uuid for (uuid,) in source]
        plan = prepare_ranges(client, as_of)
        pending = peekable(_pending_ranges(client, stat, counts, ranges, plan, source, epoch, generation,
                                           incremental))
        if not pending:
            return
        for window, users, progress in pending:
            if users is None:
                # An interrupted bulk publication must be rebuilt before applying more deltas.
                _save_progress(client, progress, published=False)
            yield from _range_messages(window, users, progress)
            # The publisher resumes this generator only after RabbitMQ accepts each message.
            _save_progress(client, progress, published=True)


def refresh_activity(stat, stats_ranges, query_range, incremental):
    def prepare_ranges(client, as_of):
        return lambda stats_range: query_range(client, stats_range, as_of)

    yield from refresh_stats(stat, stats_ranges, HOURLY_COUNTS, prepare_ranges, incremental)
