"""Per-user top recordings from the live daily counts and their labels."""
from itertools import groupby
from operator import itemgetter

from more_itertools import chunked

from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_RECORDING_COUNTS
from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.stats import USERS_PER_QUERY
from listenbrainz.clickhouse.query_worker.top_entities import refresh_top_entities


# Recording labels carry the cache fields of a recording and its release, looked up when its days were counted.
TOP_RECORDINGS = """
    ENGINE = Memory AS
    WITH counts AS (
        SELECT user_id, recording_id, release_group_id, sum(listen_count) AS listens
          FROM {user_recording_stats_daily:Identifier}
         WHERE user_id IN {users:Array(UInt32)} AND day >= {start:Date} AND day < {end:Date}
         GROUP BY user_id, recording_id, release_group_id
        HAVING listens > 0
    ), spellings AS (
        SELECT user_id, track_name, recording_mbid, artist_name, artist_mbids, release_name, release_mbid, listens,
               matched_credit, artists, caa_id, caa_release_mbid
          FROM counts ANY LEFT JOIN (
              SELECT *, true AS matched FROM {recording_metadata:Identifier}
               WHERE recording_id IN (SELECT recording_id FROM counts)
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
    SELECT *, count() OVER (PARTITION BY user_id) AS total,
           row_number() OVER (PARTITION BY user_id ORDER BY plays DESC, title DESC,
               toString(recording_mbid) DESC NULLS LAST, credit DESC, arrayMap(id -> toString(id), artist_mbids) DESC,
               album DESC NULLS LAST, toString(release_mbid) DESC NULLS LAST) AS position
      FROM recordings
   QUALIFY position <= 1000
"""

RECORDING_ROWS = """
    SELECT user_id, total, plays, title, recording_mbid, credit, artist_mbids, album, release_mbid,
           matched_credit, artists, caa_id, caa_release_mbid
      FROM top_recordings
     ORDER BY user_id, position
"""


def _recording_rows(client, users, start, end):
    for batch in chunked(users, USERS_PER_QUERY):
        params = {"users": batch, "start": start.date(), "end": end.date()}
        with temporary_table(client, "top_recordings", TOP_RECORDINGS, params), \
                client.query_rows_stream(RECORDING_ROWS, query_formats={"UUID": "string"}) as rows:
            for user_id, records in groupby(rows, itemgetter(0)):
                data = []
                invalid = 0
                for (_, total, plays, title, mbid, credit, mbids, album, release,
                     matched, artists, caa, cover) in records:
                    if not credit:  # Spark drops ranked entries that fail RecordingRecord's artist name check.
                        invalid += 1
                        continue
                    data.append({"listen_count": plays, "track_name": title, "recording_mbid": mbid,
                                 "artist_name": credit, "artist_mbids": mbids, "release_name": album,
                                 "release_mbid": release, "artists": artists if matched else None,
                                 "caa_id": caa, "caa_release_mbid": cover})
                yield {"user_id": user_id, "count": total - invalid, "data": data}


def recordings(stats_ranges=None, incremental=False):
    yield from refresh_top_entities("recordings", stats_ranges, DAILY_RECORDING_COUNTS, _recording_rows, incremental)
