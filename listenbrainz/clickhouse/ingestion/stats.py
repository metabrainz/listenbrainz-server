"""Daily count tables for live listen statistics.

A cron job periodically queues maintain_live_stats for the ClickHouse query worker. It recomputes, from listen_stat_events,
the counts of every user day that the ingestion writer changed since the previous run. A
recomputation writes the current count of every entity of the day, and a zero for each entity that
is no longer listened to, under a newer version. Recomputing is idempotent, so a failed run is
repaired by the next one, which starts from the same point.

A single query worker runs one job at a time, so two recomputations of a day never race and a
stats job never runs during one.
"""
import logging
from contextlib import closing

from clickhouse_connect.driver.external import ExternalData

from listenbrainz.clickhouse.ingestion import changes, storage
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import (
    ARTIST_METADATA, DAILY_ARTIST_COUNTS, DAILY_RECORDING_COUNTS, DAILY_RELEASE_GROUP_COUNTS, HOURLY_COUNTS,
    HOURLY_GENRE_COUNTS, INGESTION_DETAILS, RECORDING_METADATA, RELEASE_GROUP_METADATA, USER_INGESTIONS,
)
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.listens.import_state import (
    CREATE_IMPORT_STATE, get_import_state, set_import_state,
)
from listenbrainz.clickhouse.query_worker.metadata_tables import ARTISTS, MUSICBRAINZ_TABLES


logger = logging.getLogger(__name__)

SCHEMA_VERSION = "live_stats_schema"
# Bump when existing installations need to rebuild the derived tables from the event store.
CURRENT_VERSION = 2
HISTORY_APPLIED = "listen_stat_history_applied"
# The time of the previous run, in seconds on the ClickHouse server's clock.
RECOUNTED = "live_stats_recounted"
# Each run also rereads events stored this many seconds before the previous run. An insert in progress
# during that run may have become visible only after it.
OVERLAP = 60
TOUCHED = "(user_id, day) IN (SELECT user_id, day FROM touched)"

# The surviving listens of the days matching {where}.
LISTENS = f"""
    SELECT e.user_id AS user_id, e.day AS day, e.listened_at AS listened_at, e.recording_msid AS recording_msid,
           {", ".join(f"e.{column} AS {column}" for column in changes.METADATA_COLUMNS)}
      FROM {changes.EVENTS} AS e FINAL
      ANY LEFT JOIN (SELECT user_id, toNullable(toUnixTimestamp64Micro(max_created)) AS cutoff
                       FROM deleted_user_history_live FINAL) AS h USING (user_id)
     WHERE {{where}} AND toUnixTimestamp64Micro(e.created) > ifNull(h.cutoff, {changes.NO_CUTOFF})
"""


# The surviving listens of the days being recomputed, read once from the event store for all the
# recomputation's queries. The single query worker never runs two recomputations at once.
RECOMPUTED = "listen_stat_recompute"
# Emptied before and after each recomputation. The listens of one partition of users can exceed the
# server's default 50 GB limit on dropping a table.
EMPTY_RECOMPUTED = f"TRUNCATE TABLE {RECOMPUTED} SETTINGS max_table_size_to_drop = 0"


RELEASE_GROUP_LOOKUP = "release_group_lookup_live"
RELEASE_CACHES = ("release_metadata_cache", "release_group_metadata_cache")


def _select(table):
    """The table's query over the listens being recomputed, with the current caches."""
    return table.select.format(source="live_listens", artist_lookup="artist_lookup_live",
                               release_group_lookup=RELEASE_GROUP_LOOKUP)


# Each count table: the table it serves as and the key under which a recomputation replaces a count.
COUNTS = {
    "listen_stat_hours": (HOURLY_COUNTS, ("hour",)),
    "listen_stat_artists": (DAILY_ARTIST_COUNTS, ("artist_id",)),
    "listen_stat_release_groups": (DAILY_RELEASE_GROUP_COUNTS, ("release_group_id",)),
    "listen_stat_recordings": (DAILY_RECORDING_COUNTS, ("recording_id", "release_group_id")),
    "listen_stat_genres": (HOURLY_GENRE_COUNTS, ("hour", "genre")),
}
# The genre counts were added after the other counts. An installation of an earlier version creates their table
# without raising the schema version, so the other counts are not rebuilt. From then on, every recomputation
# also counts genres, and backfill_genre_counts counts the listens stored before. The genre activity stat waits
# for the backfill to complete.
GENRE_COUNTS = "listen_stat_genres"
# The first user partition that the genre backfill has not counted yet.
GENRE_BACKFILL_PROGRESS = "genre_counts_backfill_progress"
GENRE_COUNTS_BACKFILLED = "genre_counts_backfilled"
# The stored count table behind each table that the stats read.
STORED_COUNTS = {table.name: f"{name}_counts" for name, (table, _) in COUNTS.items()}
# Labels of the counted IDs, written before their counts. Labels of IDs no longer counted remain.
LABELS = {
    ARTIST_METADATA: f"{ARTIST_METADATA.name}_live",
    RECORDING_METADATA: f"{RECORDING_METADATA.name}_live",
    RELEASE_GROUP_METADATA: f"{RELEASE_GROUP_METADATA.name}_live",
}
# Recording labels also store the cache fields the recordings stat shows, looked up when a day with
# the recording is recomputed.
RECORDING_CACHE_COLUMNS = (f"matched_credit Bool, artists {ARTISTS}, caa_id Nullable(Int64), "
                           "caa_release_mbid Nullable(UUID)")
RECORDING_LABELS = f"""
    SELECT recording_id, track_name, recording_mbid, artist_name, artist_mbids, release_name, release_mbid,
           matched_credit, artists, caa_id, caa_release_mbid
      FROM ({{labels}}) AS labels
      ANY LEFT JOIN (
          SELECT recording_mbid, true AS matched_credit, artists FROM recording_artist_cache
           WHERE recording_mbid IN (SELECT recording_mbid FROM {RECOMPUTED})
      ) AS recording_artists USING (recording_mbid)
      ANY LEFT JOIN (
          SELECT release_mbid, caa_id, caa_release_mbid FROM release_metadata_cache
           WHERE release_mbid IN (SELECT release_mbid FROM {RECOMPUTED})
      ) AS releases USING (release_mbid)
"""
# The release group query stores only unmatched groups' labels. Matched groups take theirs from the cache,
# here for the groups of the recomputed releases.
MATCHED_RELEASE_GROUP_LABELS = f"""
    SELECT (true, release_group_mbid), title, artist_credit_name, artist_credit_mbids, artists, caa_id,
           caa_release_mbid
      FROM release_group_metadata_cache
     WHERE release_group_mbid IN (SELECT release_group_mbid FROM release_metadata_cache
                                   WHERE release_mbid IN (SELECT release_mbid FROM {RECOMPUTED}))
"""
# TODO: IDs and cache fields are resolved with the caches at the time of each recomputation, so a cache
# refresh leaves older days under their previous IDs and fields until those days change.


def _keys(dimensions):
    return ", ".join(("user_id", "day", *dimensions))


def _create_counts(client, name):
    table, dimensions = COUNTS[name]
    # A zero count marks an entity the day no longer has. FINAL leaves it out.
    client.command(f"""
        CREATE TABLE IF NOT EXISTS {name}_counts ({table.columns}, version UInt64, deleted UInt8)
        ENGINE = ReplacingMergeTree(version, deleted) {changes.PARTITION} ORDER BY ({_keys(dimensions)})
    """)
    client.command(f"""
        CREATE OR REPLACE VIEW {table.name}_live AS
        SELECT {_keys(dimensions)}, listen_count FROM {name}_counts FINAL
         WHERE user_id NOT IN (SELECT user_id FROM listen_stat_pending_history)
    """)


def _create_tables(client):
    for name in COUNTS:
        _create_counts(client, name)
    for table, name in LABELS.items():
        columns = f"{table.columns}, {RECORDING_CACHE_COLUMNS}" if table == RECORDING_METADATA else table.columns
        client.command(f"CREATE TABLE {name} ({columns}) ENGINE = {table.engine}")
    client.command(f"CREATE TABLE {RECOMPUTED} ENGINE = MergeTree ORDER BY (user_id, day) "
                   f"AS {LISTENS.format(where='false')}")
    # The aggregate queries derive day from listened_at and count each surviving listen as one insertion.
    client.command("CREATE OR REPLACE VIEW live_listens AS "
                   f"SELECT * EXCEPT (day), toInt8(1) AS delta FROM {RECOMPUTED}")


def _recompute(client, where, parameters=None, external_data=None, fresh=False, counts=COUNTS, labels=True):
    """Recount the days matching ``where``. ``fresh`` says the count tables hold nothing for those days yet,
    as during installation, so no count needs zeroing. ``counts`` names the count tables to recount and
    ``labels`` whether to store the labels of the recounted listens."""
    def run(query):
        # The listens being recomputed are stored in key order, so each count query aggregates one user
        # at a time instead of holding every group of the batch in memory. ClickHouse keeps that order
        # through the lookup joins from 25.12 on.
        client.command(query, parameters=parameters, external_data=external_data() if external_data else None,
                       settings={"async_insert": 0, "optimize_aggregation_in_order": 1})

    # Discard any listens left by a failed recomputation before loading the next batch.
    client.command(EMPTY_RECOMPUTED)
    run(f"INSERT INTO {RECOMPUTED} {LISTENS.format(where=where)}")
    for table, name in LABELS.items() if labels else ():
        columns = "release_group_id, release_group_name, artist_name, artist_mbids " \
            if table == RELEASE_GROUP_METADATA else ""
        query = RECORDING_LABELS.format(labels=_select(table)) if table == RECORDING_METADATA else _select(table)
        run(f"INSERT INTO {name} {columns and f'({columns})'} {query}")
        if table == RELEASE_GROUP_METADATA:
            run(f"INSERT INTO {name} {MATCHED_RELEASE_GROUP_LABELS}")
    for name, (table, dimensions) in counts.items():
        keys = _keys(dimensions)
        version = "toUInt64(toUnixTimestamp64Micro(now64(6)))"
        if fresh:
            # Every count is positive. Regrouping with the stored counts would aggregate the whole batch
            # again, out of order.
            run(f"""
                INSERT INTO {name}_counts ({keys}, listen_count, version, deleted)
                SELECT {keys}, listen_count, {version}, 0 FROM ({_select(table)})
            """)
            continue
        run(f"""
            INSERT INTO {name}_counts ({keys}, listen_count, version, deleted)
            SELECT {keys}, sum(listen_count) AS listen_count, {version}, listen_count = 0
              FROM (SELECT {keys}, listen_count FROM ({_select(table)})
                    UNION ALL
                    SELECT {keys}, toInt64(0) FROM {name}_counts FINAL WHERE {where})
             GROUP BY {keys}
        """)
    # Release the scratch space immediately after a successful recomputation.
    client.command(EMPTY_RECOMPUTED)


def _recount_days(client, since):
    """Recompute and announce the user days with events stored since ``since``."""
    # Capture the original creation times before reading the rest of each day. Old plays on a
    # newly touched day need not force a full popularity recount for the user.
    days = client.query(f"""
        SELECT user_id, day, min(toUnixTimestamp64Micro(created)), max(deleted) FROM {changes.EVENTS}
         WHERE inserted_at >= fromUnixTimestamp({{since:Int64}}) GROUP BY user_id, day ORDER BY user_id, day
    """, parameters={"since": max(since, 0)}).result_rows
    if not days:
        return
    data = "".join(f"{user}\t{day.isoformat()}\n" for user, day, _, _ in days).encode()

    def touched():
        return ExternalData(file_name="touched", data=data, fmt="TabSeparated", structure="user_id UInt32, day Date")

    _recompute(client, TOUCHED, external_data=touched)
    details = "".join(f"{user}\t{day.isoformat()}\t{earliest}\t{deleted}\n"
                      for user, day, earliest, deleted in days).encode()
    changes.notify_days(client, ExternalData(file_name="touched", data=details, fmt="TabSeparated",
                                            structure="user_id UInt32, day Date, earliest_created_us Int64, "
                                                      "force_recount UInt8"))


def _apply_history_cutoffs(client):
    """Recompute every user with an unapplied history cutoff, which hides the user's counts until then."""
    pending = client.query("""
        SELECT user_id, toUnixTimestamp64Micro(max_created) FROM deleted_user_history_live FINAL
         WHERE user_id IN (SELECT user_id FROM listen_stat_pending_history) ORDER BY user_id
    """).result_rows
    for user, cutoff in pending:
        _recompute(client, "user_id = {user:UInt32}", parameters={"user": user})
        # Keep the cutoff pending until notification succeeds, even if the user never listens again.
        # The single query worker cannot consume the notification during maintenance.
        changes.notify_history(client, user)
        # A newer cutoff stored meanwhile keeps the user hidden until the next run applies it.
        client.insert(HISTORY_APPLIED, [(user, cutoff)], column_names=["user_id", "cutoff"],
                      settings={"async_insert": 0})


def _server_time(client):
    return client.command("SELECT toUnixTimestamp(now())")


def maintain(client):
    """Install the stats tables if needed and recount what changed since the previous run."""
    ensure_stats(client)
    _refresh_release_group_lookup(client)
    started = _server_time(client)
    _recount_days(client, get_import_state(client, RECOUNTED) - OVERLAP)
    _apply_history_cutoffs(client)
    set_import_state(client, RECOUNTED, started)


# A recomputation's queries, and above all the first installation's recount of every partition, can
# run far longer than the client's default 300 second read timeout. The timeout does not stop the
# query on the server, so the failed job would leave it running while the next run starts over.
RECOMPUTE_TIMEOUT = 7200


def maintain_live_stats():
    """Query worker job for maintain(). It publishes no results."""
    with closing(ClickHouseConnection.from_config().connect(send_receive_timeout=RECOMPUTE_TIMEOUT)) as client:
        maintain(client)


def trim_live_stats():
    """Daily query worker job that trims the live listen store and old day notifications."""
    with closing(ClickHouseConnection.from_config().connect(send_receive_timeout=RECOMPUTE_TIMEOUT)) as client:
        ensure_stats(client)
        changes.trim(client)


def _create_lookups(client):
    for table in MUSICBRAINZ_TABLES:
        if table.name in ("artist_metadata_cache", "recording_artist_cache", "release_metadata_cache",
                          "release_group_metadata_cache", "recording_genre_cache"):
            client.command(f"CREATE TABLE IF NOT EXISTS {table.name} ({table.columns}) "
                           f"ENGINE = MergeTree ORDER BY {table.order_by}")
    client.command("""
        CREATE VIEW IF NOT EXISTS artist_lookup_live AS
        SELECT artist_mbid AS mbid, toNullable(artist_id) AS mb_artist_id, toNullable(artist_name) AS canonical_name
          FROM artist_metadata_cache
    """)
    _refresh_release_group_lookup(client)


def _refresh_release_group_lookup(client):
    """Rebuild the release group of each cached release if a release cache changed since the last build.

    The lookup is a Join table: ClickHouse keeps its hash table in memory, so a recomputation joins it
    without joining the caches and hashing their releases again. Replacing it is atomic.
    """
    # Any insert, replacement, truncation or merge of a cache changes the names or times of its parts.
    caches = client.query("""
        SELECT sipHash64(arraySort(groupArray((table, name, modification_time)))) FROM system.parts
         WHERE database = currentDatabase() AND active AND table IN {caches:Array(String)}
    """, parameters={"caches": list(RELEASE_CACHES)}).first_row[0]
    if caches == get_import_state(client, RELEASE_GROUP_LOOKUP):
        return
    # Also replaces the view that served as the lookup before.
    client.command(f"""
        CREATE OR REPLACE TABLE {RELEASE_GROUP_LOOKUP} (release_mbid UUID, group_mbid Nullable(UUID), has_title Bool)
        ENGINE = Join(ANY, LEFT, release_mbid) AS
        SELECT release_mbid, toNullable(release_group_mbid), notEmpty(title)
          FROM release_metadata_cache INNER JOIN release_group_metadata_cache USING (release_group_mbid)
    """)
    # A cache changed during the build changes the parts again, so the next run rebuilds.
    set_import_state(client, RELEASE_GROUP_LOOKUP, caches)


def _initialize_stats(client):
    # An interrupted installation starts over and counts the listens already stored.
    client.command(storage.CREATE_USER_HISTORY)
    changes.create_change_tables(client)
    started = _server_time(client)
    for name in [*(f"{name}_counts" for name in COUNTS), *LABELS.values(), RECOMPUTED]:
        client.command(f"DROP TABLE IF EXISTS {name} SYNC SETTINGS max_table_size_to_drop = 0")
    _create_lookups(client)
    client.command(f"""CREATE TABLE IF NOT EXISTS {HISTORY_APPLIED} (user_id UInt32, cutoff Int64)
                       ENGINE = ReplacingMergeTree(cutoff) ORDER BY user_id""")
    client.command(f"""
        CREATE VIEW IF NOT EXISTS listen_stat_pending_history AS
        SELECT h.user_id FROM (SELECT * FROM deleted_user_history_live FINAL) AS h
          ANY LEFT JOIN (SELECT user_id, toNullable(cutoff) AS applied FROM {HISTORY_APPLIED} FINAL) AS a
          USING (user_id)
         WHERE toUnixTimestamp64Micro(h.max_created) > ifNull(applied, {changes.NO_CUTOFF})
    """)
    # The counts leave out listens hidden by every existing cutoff, so those cutoffs are applied.
    client.command(f"""INSERT INTO {HISTORY_APPLIED} (user_id, cutoff)
                       SELECT user_id, toUnixTimestamp64Micro(max_created) FROM deleted_user_history_live FINAL""",
                   settings={"async_insert": 0})
    _create_tables(client)
    # Count one partition of users at a time, so a recomputation holds only that partition's listens.
    partition = f"intDiv(user_id, {changes.USERS_PER_PARTITION})"
    for (number,) in client.query(f"SELECT DISTINCT {partition} FROM {changes.EVENTS} ORDER BY 1").result_rows:
        _recompute(client, f"{partition} = {{partition:UInt32}}", parameters={"partition": number}, fresh=True)
    client.command(f"CREATE TABLE IF NOT EXISTS {USER_INGESTIONS.name}_live ({USER_INGESTIONS.columns}) "
                   f"ENGINE = {USER_INGESTIONS.engine}")
    # Later runs recount only events stored from here on.
    set_import_state(client, RECOUNTED, started)


def _has_genres(client):
    return bool(client.query("SELECT 1 FROM recording_genre_cache LIMIT 1").result_rows)


def _add_genre_counts(client):
    """Create the genre counts of an installation that predates them, or that lost them, for
    backfill_genre_counts to fill. Also completes a creation interrupted between the table and its view."""
    table = client.command(f"EXISTS TABLE {GENRE_COUNTS}_counts")
    if table and client.command(f"EXISTS TABLE {HOURLY_GENRE_COUNTS.name}_live"):
        return
    if not table:
        # A new table holds only what recounts store from now on, so every partition needs the backfill.
        # Reset first: an interruption before the table exists only repeats this.
        set_import_state(client, GENRE_COUNTS_BACKFILLED, 0)
        set_import_state(client, GENRE_BACKFILL_PROGRESS, 0)
    genres = next(table for table in MUSICBRAINZ_TABLES if table.name == "recording_genre_cache")
    client.command(f"CREATE TABLE IF NOT EXISTS {genres.name} ({genres.columns}) "
                   f"ENGINE = MergeTree ORDER BY {genres.order_by}")
    _create_counts(client, GENRE_COUNTS)


def ensure_ingestion_details(client):
    """Upgrade existing notification tables without rebuilding the live stats or losing pending days."""
    if client.command("""
        SELECT count() > 0 AND countIf(name IN ('earliest_created_us', 'force_recount')) < 2
          FROM system.columns
         WHERE database = currentDatabase() AND table = 'user_listen_ingestions_live'
    """):
        columns = ", ".join(f"ADD COLUMN IF NOT EXISTS {column}" for column in INGESTION_DETAILS)
        client.command(f"ALTER TABLE user_listen_ingestions_live {columns}")


def ensure_stats(client):
    """Install or upgrade the live stats tables."""
    client.command(CREATE_IMPORT_STATE)
    if get_import_state(client, SCHEMA_VERSION) >= CURRENT_VERSION:
        ensure_ingestion_details(client)
        _add_genre_counts(client)
        return
    _initialize_stats(client)
    ensure_ingestion_details(client)
    # The installation counted the genres of every stored listen, unless the genre cache was still empty, as
    # before the first metadata cache update.
    set_import_state(client, GENRE_COUNTS_BACKFILLED, int(_has_genres(client)))
    set_import_state(client, GENRE_BACKFILL_PROGRESS, 0)
    set_import_state(client, SCHEMA_VERSION, CURRENT_VERSION)


def backfill_genre_counts():
    """Query worker job that counts the genres of the listens stored before the genre counts existed.

    It recounts one user partition at a time and resumes after the last partition it finished. Each partition's
    stored genre counts are dropped first: recounts since the table was created may have stored genres that the
    current cache or the surviving listens no longer give. The count table is partitioned by the same user
    partitions. Genre activity is skipped until the backfill completes, so it never reads a dropped partition.
    """
    with closing(ClickHouseConnection.from_config().connect(send_receive_timeout=RECOMPUTE_TIMEOUT)) as client:
        ensure_stats(client)
        if get_import_state(client, GENRE_COUNTS_BACKFILLED):
            logger.info("The genre counts are already backfilled")
            return
        if not _has_genres(client):
            logger.warning("Not backfilling the genre counts while recording_genre_cache is empty. "
                           "Run `manage.py clickhouse update_metadata_cache` first.")
            return
        partition = f"intDiv(user_id, {changes.USERS_PER_PARTITION})"
        pending = client.query(f"""
            SELECT DISTINCT {partition} AS number FROM {changes.EVENTS}
             WHERE number >= {{start:UInt32}} ORDER BY number
        """, parameters={"start": get_import_state(client, GENRE_BACKFILL_PROGRESS)}).result_rows
        for (number,) in pending:
            logger.info("Backfilling the genre counts of user partition %d", number)
            client.command(f"ALTER TABLE {GENRE_COUNTS}_counts DROP PARTITION {number:d}",
                           settings={"max_partition_size_to_drop": 0})
            _recompute(client, f"{partition} = {{partition:UInt32}}", parameters={"partition": number}, fresh=True,
                       counts={GENRE_COUNTS: COUNTS[GENRE_COUNTS]}, labels=False)
            set_import_state(client, GENRE_BACKFILL_PROGRESS, number + 1)
        set_import_state(client, GENRE_COUNTS_BACKFILLED, 1)
        # A later backfill, after the table is recreated, starts over.
        set_import_state(client, GENRE_BACKFILL_PROGRESS, 0)
        logger.info("Backfilled the genre counts")
