"""The live stats tables: their columns, and the query that computes each from listens.

listen_stat_recompute feeds a query the surviving listens of the days being recounted, each with delta = 1
(see ingestion.stats). The tables are stored with a _live suffix.
"""
from dataclasses import dataclass

from listenbrainz.clickhouse.query_worker.metadata_tables import ARTISTS


@dataclass(frozen=True)
class ListenAggregate:
    name: str
    columns: str
    engine: str
    select: str = ""  # SELECT from {source}, the listens being counted, each with delta = 1.


HOURLY_COUNTS = ListenAggregate(
    name="hourly_listen_counts",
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
# even for an old listen or a deletion of a user's final listen. The maintenance job
# writes its rows. Old notifications and history deletions always require a recount.
INGESTION_DETAILS = (
    "earliest_created_us SimpleAggregateFunction(min, Int64) DEFAULT -9223372036854775808",
    "force_recount SimpleAggregateFunction(max, UInt8) DEFAULT 1",
)
USER_INGESTIONS = ListenAggregate(
    name="user_listen_ingestions",
    columns="epoch UInt64, day Date, user_id UInt32, last_created SimpleAggregateFunction(max, DateTime64(3)), "
            + ", ".join(INGESTION_DETAILS),
    engine="AggregatingMergeTree ORDER BY (epoch, day, user_id)",
)

# The artist counts and labels must resolve a credit to the same integer ID.
# A credit without MBIDs yields one row with a NULL credit_mbid, which matches no artist in {artist_lookup},
# keyed by a UUID mbid.
RESOLVED_ARTISTS = """
    WITH credits AS (
        SELECT user_id, listened_at, delta, artist_name,
               arrayJoin(emptyArrayToSingle(CAST(artist_credit_mbids AS Array(Nullable(UUID))))) AS credit_mbid
          FROM {source}
    ), resolved AS (
        SELECT user_id, listened_at, delta, ifNull(toString(credit_mbid), '') AS artist_mbid,
               if(isNull(mb_artist_id),
                  bitOr(reinterpretAsUInt128(sipHash128(artist_mbid, lowerUTF8(artist_name))),
                        bitShiftLeft(toUInt128(1), 127)),
                  toUInt128(assumeNotNull(mb_artist_id))) AS artist_id,
               coalesce(canonical_name, artist_name) AS display_name
          FROM credits ANY LEFT JOIN {artist_lookup} ON credits.credit_mbid = mbid
    )
"""

DAILY_ARTIST_COUNTS = ListenAggregate(
    name="user_artist_stats_daily",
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
    columns="user_id UInt32, day Date, release_group_id Tuple(Bool, UUID), listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, release_group_id)",
    select=RESOLVED_RELEASE_GROUPS + """
        SELECT user_id, toDate(listened_at, 'UTC') AS day, release_group_id, sum(delta) AS listen_count
          FROM resolved GROUP BY user_id, day, release_group_id
    """,
)

# Matched groups take their labels from the MusicBrainz cache. Only unmatched groups need
# labels from the listens. The ordered artist MBIDs are part of their key.
RELEASE_GROUP_METADATA = ListenAggregate(
    name="release_group_metadata",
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

# The API counts the same recording separately on different releases within a release group.
# Hash track, artist and release names as submitted, so each spelling keeps its own count.
RECORDING_ID = """reinterpretAsUInt128(sipHash128(
    recording_name, ifNull(toString(recording_mbid), ''), artist_name, artist_credit_mbids,
    ifNull(release_name, ''), ifNull(toString(release_mbid), '')
))"""

DAILY_RECORDING_COUNTS = ListenAggregate(
    name="user_recording_stats_daily",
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

# As in Spark, each genre of a recording in recording_genre_cache counts the recording's listens. Listens to
# recordings without a genre are left out.
HOURLY_GENRE_COUNTS = ListenAggregate(
    name="user_genre_stats_hourly",
    columns="user_id UInt32, day Date, hour UInt8, genre LowCardinality(String), listen_count Int64",
    engine="SummingMergeTree PARTITION BY toYear(day) ORDER BY (user_id, day, hour, genre)",
    select="""
        SELECT user_id, toDate(listened_at, 'UTC') AS day, toHour(listened_at, 'UTC') AS hour, genre,
               sum(delta) AS listen_count
          FROM {source} AS listens
         INNER JOIN (
            SELECT recording_mbid, genre FROM recording_genre_cache
             WHERE recording_mbid IN (SELECT recording_mbid FROM {source})
         ) AS genres ON listens.recording_mbid = genres.recording_mbid
         GROUP BY user_id, day, hour, genre
    """,
)

LISTEN_AGGREGATES = (USER_INGESTIONS, HOURLY_COUNTS, HOURLY_GENRE_COUNTS, DAILY_ARTIST_COUNTS, ARTIST_METADATA,
                     DAILY_RELEASE_GROUP_COUNTS, RELEASE_GROUP_METADATA, DAILY_RECORDING_COUNTS, RECORDING_METADATA)
