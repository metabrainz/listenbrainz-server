"""Per-user top recordings from the live daily counts and their labels."""
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_RECORDING_COUNTS
from listenbrainz.clickhouse.query_worker.top_entities import (
    ENTITY_LIMIT, query_entity_batches, refresh_top_entities, summed_counts,
)


# Recording IDs distinguish spellings. Look up all their labels to combine case variants before ranking.
RECORDING_COUNTS = summed_counts(DAILY_RECORDING_COUNTS, "recording_id, release_group_id")

RECORDING_ROWS = """
    WITH spellings AS (
        SELECT user_id, track_name, recording_mbid, artist_name, artist_mbids, release_name, release_mbid, listens,
               matched_credit, artists, caa_id, caa_release_mbid
          FROM entity_counts ANY LEFT JOIN (
              SELECT *, true AS matched FROM {{recording_metadata:Identifier}}
               WHERE recording_id IN (SELECT recording_id FROM entity_counts)
          ) AS metadata USING (recording_id)
         WHERE NOT throwIf(matched = 0, 'Missing metadata for a counted recording')
    ), recordings AS (
        WITH min((track_name, artist_name, release_name)) AS names
        SELECT user_id, names.1 AS title, recording_mbid, names.2 AS credit, artist_mbids,
               nullIf(names.3, '') AS album, release_mbid, sum(listens) AS plays,
               any(matched_credit) AS matched_credit, any(artists) AS artists, any(caa_id) AS caa_id,
               any(caa_release_mbid) AS caa_release_mbid
          FROM spellings
         GROUP BY user_id, lowerUTF8(track_name), recording_mbid, lowerUTF8(artist_name), artist_mbids,
                  lowerUTF8(release_name), release_mbid
    )
    SELECT user_id, count() OVER (PARTITION BY user_id) AS total, plays, title, recording_mbid, credit,
           artist_mbids, album, release_mbid, matched_credit, artists, caa_id, caa_release_mbid
      FROM recordings
     ORDER BY user_id, plays DESC, title DESC, toString(recording_mbid) DESC NULLS LAST, credit DESC,
              arrayMap(id -> toString(id), artist_mbids) DESC, album DESC NULLS LAST,
              toString(release_mbid) DESC NULLS LAST
     LIMIT {limit} BY user_id
"""


def recording_rows(client, users, start, end, stats_range, limit=ENTITY_LIMIT):
    query = RECORDING_ROWS.format(limit=limit)
    for user_id, records in query_entity_batches(client, users, start, end, RECORDING_COUNTS, query):
        data = []
        invalid = 0
        for (_, total, plays, title, mbid, credit, mbids, album, release,
             matched, artists, caa, cover) in records:
            # TODO: Spark drops ranked entries that fail RecordingRecord's artist name check, so these
            # stats do too, for parity. Revisit whether recordings without an artist name should be kept.
            if not credit:
                invalid += 1
                continue
            data.append({"listen_count": plays, "track_name": title, "recording_mbid": mbid,
                         "artist_name": credit, "artist_mbids": mbids, "release_name": album,
                         "release_mbid": release, "artists": artists if matched else None,
                         "caa_id": caa, "caa_release_mbid": cover})
        yield {"user_id": user_id, "count": total - invalid, "data": data}


def recordings(stats_ranges=None, incremental=False):
    yield from refresh_top_entities("recordings", stats_ranges, DAILY_RECORDING_COUNTS, recording_rows, incremental)
