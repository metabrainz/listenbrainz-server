"""Per-user top artists from the live daily counts and their labels."""
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_ARTIST_COUNTS
from listenbrainz.clickhouse.query_worker.top_entities import ENTITY_LIMIT, ranked_entities, refresh_top_entities


LABELS = """
    SELECT artist_id, toNullable(min(display_name)) AS artist_name, min(artist_mbid) AS mbid
      FROM {artist_metadata:Identifier}
     WHERE artist_id IN (SELECT artist_id FROM entity_counts)
     GROUP BY artist_id
"""


FIELDS = "artist_name, nullIf(mbid, '') AS result_mbid"
# The artist map shares these, so that it covers the same top artists.
TIE_BREAKERS = "artist_name DESC, result_mbid DESC NULLS LAST"


def artist_rows(client, users, start, end, stats_range, limit=ENTITY_LIMIT):
    for user_id, records in ranked_entities(client, DAILY_ARTIST_COUNTS, users, start, end, "artist_id",
                                            FIELDS, TIE_BREAKERS, LABELS, limit):
        data = []
        invalid = 0
        for _, listens, total, name, mbid in records:
            if name is None:
                raise RuntimeError("Missing artist metadata for a ranked artist")
            if name:
                data.append({"artist_name": name, "artist_mbid": mbid, "listen_count": listens})
            else:
                invalid += 1
        yield {"user_id": user_id, "count": total - invalid, "data": data}


def artists(stats_ranges=None, incremental=False):
    yield from refresh_top_entities("artists", stats_ranges, DAILY_ARTIST_COUNTS, artist_rows, incremental)
