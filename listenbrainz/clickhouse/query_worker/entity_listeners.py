"""Top listeners and uncapped totals for each MusicBrainz artist and release group."""
from datetime import datetime, timezone

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import listener_messages
from listenbrainz.clickhouse.query_worker.artist_map import ensure_country_cache
from listenbrainz.clickhouse.query_worker.listens.aggregates import aggregate_client
from listenbrainz.clickhouse.query_worker.stats import bulk_messages
from listenbrainz.clickhouse.query_worker.top_entities import entity_range


# Totals include listeners outside this list.
TOP_LISTENERS = 10
BATCH_SIZE = 1000

# Sum by internal ID first, then combine fallback and MusicBrainz IDs for the same artist.
# The artist country cache supplies the same set of artists as Spark, including null countries.
ARTIST_PLAYS = """
    SELECT user_id, mbid, sum(plays) AS listens
      FROM (
          SELECT user_id, artist_id, sum(listen_count) AS plays
            FROM {user_artist_stats_daily:Identifier}
           WHERE day >= {start:Date} AND day < {end:Date}
           GROUP BY user_id, artist_id
      ) AS counts
      INNER JOIN (
          SELECT artist_id, toUUID(artist_mbid) AS mbid
            FROM {artist_metadata:Identifier} FINAL WHERE notEmpty(artist_mbid)
      ) AS artists USING (artist_id)
     GROUP BY user_id, mbid
"""

# Only matched release groups have an MBID. The other IDs are hashes of submitted labels.
RELEASE_GROUP_PLAYS = """
    SELECT user_id, release_group_id.2 AS mbid, sum(listen_count) AS listens
      FROM {user_release_group_stats_daily:Identifier}
     WHERE day >= {start:Date} AND day < {end:Date} AND release_group_id.1
     GROUP BY user_id, mbid
"""


def _query(plays, labels):
    # Keep a bounded set per entity. Negating both values orders by plays, then user ID, descending.
    # Join the display metadata only once per entity, after ranking.
    return f"""
        SELECT totals.*, labels.* EXCEPT (mbid)
          FROM (
              SELECT mbid, sum(listens) AS total_listen_count, count() AS total_user_count,
                     groupArraySorted({TOP_LISTENERS})((-listens, -toInt64(user_id))) AS listeners
                FROM ({plays})
               GROUP BY mbid
          ) AS totals
          INNER JOIN ({labels}) AS labels USING (mbid)
         SETTINGS optimize_aggregation_in_order = 1, join_algorithm = 'full_sorting_merge',
                  max_bytes_before_external_group_by = 4294967296, max_bytes_before_external_sort = 4294967296
    """


QUERIES = {
    "artists": _query(ARTIST_PLAYS, """
        SELECT artist_mbid AS mbid, artist_name FROM artist_country_cache WHERE notEmpty(artist_name)
    """),
    "release_groups": _query(RELEASE_GROUP_PLAYS, """
        SELECT release_group_mbid AS mbid, title, artist_credit_name, artist_credit_mbids, caa_id, caa_release_mbid
          FROM release_group_metadata_cache WHERE notEmpty(title)
    """),
}


def _documents(entity, rows):
    fields = ("artist_name",) if entity == "artists" else (
        "release_group_name", "artist_name", "artist_mbids", "caa_id", "caa_release_mbid"
    )
    for mbid, plays, users, listeners, *labels in rows:
        yield {
            listener_messages.ENTITIES[entity]: mbid,
            **dict(zip(fields, labels, strict=True)),
            "total_listen_count": plays,
            "total_user_count": users,
            "listeners": [{"listen_count": -count, "user_id": -user} for count, user in listeners],
        }


def entity_listeners(stats_ranges=None, entities=None):
    ranges = ALLOWED_STATISTICS_RANGE if stats_ranges is None else stats_ranges
    entities = listener_messages.ENTITIES if entities is None else entities
    if not ranges or any(r not in ALLOWED_STATISTICS_RANGE for r in ranges):
        raise ValueError(f"Invalid listener stats ranges: {ranges}")
    if not entities or any(entity not in QUERIES for entity in entities):
        raise ValueError(f"Invalid listener entities: {entities}")

    as_of = datetime.now(timezone.utc)
    with aggregate_client() as client:
        if "artists" in entities:
            ensure_country_cache(client)
        epoch = client.command("SELECT toUnixTimestamp64Micro(now64(6))")
        run_id = f"{as_of:%Y%m%d%H%M%S%f}-{epoch:020d}"
        for stats_range in dict.fromkeys(ranges):
            start, end, query_end = entity_range(stats_range, as_of)
            params = {"start": start.date(), "end": query_end.date()}
            for entity in dict.fromkeys(entities):
                message = {"type": f"clk_{entity}_listeners", "stats_range": stats_range, "run_id": run_id,
                           "epoch": epoch, "from_ts": int(start.timestamp()), "to_ts": int(end.timestamp())}
                with client.query_rows_stream(QUERIES[entity], parameters=params,
                                              query_formats={"UUID": "string"}) as rows:
                    yield from bulk_messages(message, _documents(entity, rows), BATCH_SIZE)
