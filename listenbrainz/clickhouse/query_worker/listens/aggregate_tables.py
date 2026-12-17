"""ClickHouse tables maintained from signed listen changes."""
from dataclasses import dataclass

from listenbrainz.clickhouse.query_worker.listens.import_state import STATS_EPOCH
from listenbrainz.clickhouse.query_worker.metadata_tables import ARTISTS


@dataclass(frozen=True)
class ListenAggregate:
    name: str
    source_columns: tuple[str, ...]
    columns: str
    engine: str
    select: str  # SELECT from {source}, with delta = +1 for an insert and -1 for a deletion.


HOURLY_COUNTS = ListenAggregate(
    name="hourly_listen_counts",
    source_columns=("user_id", "listened_at"),
    columns="user_id UInt32, day Date, hour UInt8, listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, hour)",
    select="""
        SELECT user_id, toDate(listened_at, 'UTC') AS day, toHour(listened_at, 'UTC') AS hour,
               sum(delta) AS listen_count
          FROM {source}
         GROUP BY user_id, day, hour
    """,
)

# Group changes by ingestion epoch so a stats run can find changes since publication,
# even for an old listen or a deletion of a user's final listen.
USER_INGESTIONS = ListenAggregate(
    name="user_listen_ingestions",
    source_columns=("user_id", "listened_at", "created"),
    columns="epoch UInt64, day Date, user_id UInt32, last_created SimpleAggregateFunction(max, DateTime64(3))",
    engine="AggregatingMergeTree ORDER BY (epoch, day, user_id)",
    select=f"""
        SELECT (SELECT max(last_id) FROM import_state WHERE name = '{STATS_EPOCH}') AS epoch,
               toDate(listened_at, 'UTC') AS day, user_id, max(created) AS last_created
          FROM {{source}} GROUP BY day, user_id
    """,
)

# Both views must resolve an incoming credit to the same integer ID.
ARTIST_SOURCE_COLUMNS = ("user_id", "listened_at", "artist_credit_mbids", "artist_name")
RESOLVED_ARTISTS = """
    WITH credits AS (
        SELECT user_id, listened_at, delta, artist_name,
               arrayJoin(emptyArrayToSingle(arrayMap(x -> toString(x), artist_credit_mbids))) AS artist_mbid
          FROM {source}
    ), resolved AS (
        SELECT user_id, listened_at, delta, artist_mbid,
               if(isNull(mb_artist_id),
                  bitOr(reinterpretAsUInt128(sipHash128(artist_mbid, lowerUTF8(artist_name))),
                        bitShiftLeft(toUInt128(1), 127)),
                  toUInt128(assumeNotNull(mb_artist_id))) AS artist_id,
               coalesce(canonical_name, artist_name) AS display_name
          FROM credits ANY LEFT JOIN {artist_lookup} ON artist_mbid = mbid
    )
"""

DAILY_ARTIST_COUNTS = ListenAggregate(
    name="user_artist_stats_daily",
    source_columns=ARTIST_SOURCE_COLUMNS,
    columns="user_id UInt32, day Date, artist_id UInt128, listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, artist_id)",
    select=RESOLVED_ARTISTS + """
        SELECT user_id, toDate(listened_at, 'UTC') AS day, artist_id, sum(delta) AS listen_count
          FROM resolved
         GROUP BY user_id, day, artist_id
    """,
)

ARTIST_METADATA = ListenAggregate(
    name="artist_metadata",
    source_columns=ARTIST_SOURCE_COLUMNS,
    columns="""artist_id UInt128, artist_mbid SimpleAggregateFunction(min, String),
               display_name SimpleAggregateFunction(min, String)""",
    engine="AggregatingMergeTree ORDER BY artist_id",
    select=RESOLVED_ARTISTS + """
        SELECT artist_id, min(artist_mbid) AS artist_mbid, min(display_name) AS display_name
          FROM resolved
         WHERE delta > 0
         GROUP BY artist_id
    """,
)

RELEASE_GROUP_SOURCE_COLUMNS = ("user_id", "listened_at", "release_mbid", "release_name", "artist_name",
                                "artist_credit_mbids")
# The flag keeps real MusicBrainz UUIDs separate from hashes of submitted credits.
RELEASE_GROUP_ID = """(isNotNull(group_mbid), coalesce(group_mbid, reinterpretAsUUID(sipHash128(
    lowerUTF8(ifNull(release_name, '')), lowerUTF8(artist_name), artist_credit_mbids
))))"""
RESOLVED_RELEASE_GROUPS = f"""
    WITH resolved AS (
        SELECT user_id, listened_at, delta, release_name, artist_name, artist_credit_mbids,
               {RELEASE_GROUP_ID} AS release_group_id
          FROM {{source}} ANY LEFT JOIN {{release_group_lookup}} USING (release_mbid)
         WHERE if(isNull(group_mbid), notEmpty(release_name), has_title)
    )
"""

DAILY_RELEASE_GROUP_COUNTS = ListenAggregate(
    name="user_release_group_stats_daily",
    source_columns=RELEASE_GROUP_SOURCE_COLUMNS,
    columns="user_id UInt32, day Date, release_group_id Tuple(Bool, UUID), listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, release_group_id)",
    select=RESOLVED_RELEASE_GROUPS + """
        SELECT user_id, toDate(listened_at, 'UTC') AS day, release_group_id, sum(delta) AS listen_count
          FROM resolved GROUP BY user_id, day, release_group_id
    """,
)

# Canonical metadata is seeded once from MusicBrainz. Only unmapped groups need
# labels from the listen stream. The ordered artist MBIDs are part of their key.
RELEASE_GROUP_METADATA = ListenAggregate(
    name="release_group_metadata",
    source_columns=RELEASE_GROUP_SOURCE_COLUMNS,
    columns=f"""release_group_id Tuple(Bool, UUID), release_group_name SimpleAggregateFunction(min, String),
                artist_name SimpleAggregateFunction(min, String), artist_mbids Array(UUID), artists {ARTISTS},
                caa_id Nullable(Int64), caa_release_mbid Nullable(UUID)""",
    engine="AggregatingMergeTree ORDER BY release_group_id",
    select=RESOLVED_RELEASE_GROUPS + """
        SELECT release_group_id, min(assumeNotNull(release_name)) AS release_group_name,
               min(resolved.artist_name) AS artist_name, any(artist_credit_mbids) AS artist_mbids
          FROM resolved WHERE delta > 0 AND NOT release_group_id.1
         GROUP BY release_group_id
    """,
)

RECORDING_SOURCE_COLUMNS = ("user_id", "listened_at", "recording_name", "recording_mbid", "artist_name",
                            "artist_credit_mbids", "release_name", "release_mbid")
# The API counts the same recording separately on different releases within a release group.
# Hash track, artist and release names as submitted so a deletion decrements the count for that exact spelling.
RECORDING_ID = """reinterpretAsUInt128(sipHash128(
    recording_name, ifNull(toString(recording_mbid), ''), artist_name, artist_credit_mbids,
    ifNull(release_name, ''), ifNull(toString(release_mbid), '')
))"""

DAILY_RECORDING_COUNTS = ListenAggregate(
    name="user_recording_stats_daily",
    source_columns=RECORDING_SOURCE_COLUMNS,
    columns="user_id UInt32, day Date, recording_id UInt128, release_group_id Tuple(Bool, UUID), listen_count Int64",
    engine="""SummingMergeTree(listen_count) PARTITION BY toYear(day) PRIMARY KEY (user_id, day)
              ORDER BY (user_id, day, recording_id, release_group_id)""",
    select=f"""
        SELECT user_id, toDate(listened_at, 'UTC') AS day, {RECORDING_ID} AS recording_id,
               {RELEASE_GROUP_ID} AS release_group_id, sum(delta) AS listen_count
          FROM {{source}} ANY LEFT JOIN {{release_group_lookup}} USING (release_mbid)
         GROUP BY user_id, day, recording_id, release_group_id
    """,
)

RECORDING_METADATA = ListenAggregate(
    name="recording_metadata",
    source_columns=RECORDING_SOURCE_COLUMNS,
    columns="""recording_id UInt128, track_name String, recording_mbid Nullable(UUID), artist_name String,
               artist_mbids Array(UUID), release_name String, release_mbid Nullable(UUID)""",
    engine="ReplacingMergeTree ORDER BY recording_id",
    select=f"""
        SELECT DISTINCT {RECORDING_ID} AS recording_id, recording_name AS track_name, recording_mbid,
               artist_name, artist_credit_mbids AS artist_mbids, ifNull(changes.release_name, '') AS release_name,
               release_mbid
          FROM {{source}} AS changes WHERE delta > 0
    """,
)

# Sources are counted as submitted. The stats job normalizes them, so a new or corrected name
# applies to the next refresh without rebuilding this table.
DAILY_LISTEN_SOURCE_COUNTS = ListenAggregate(
    name="user_listen_source_stats_daily",
    source_columns=("user_id", "listened_at", "listen_source"),
    columns="user_id UInt32, day Date, listen_source LowCardinality(String), listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, listen_source)",
    select="""
        SELECT user_id, toDate(listened_at, 'UTC') AS day, listen_source, sum(delta) AS listen_count
          FROM {source}
         GROUP BY user_id, day, listen_source
    """,
)

LISTEN_AGGREGATES = (USER_INGESTIONS, HOURLY_COUNTS, DAILY_ARTIST_COUNTS, ARTIST_METADATA,
                     DAILY_RELEASE_GROUP_COUNTS, RELEASE_GROUP_METADATA, DAILY_RECORDING_COUNTS, RECORDING_METADATA,
                     DAILY_LISTEN_SOURCE_COUNTS)
