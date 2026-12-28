"""Per-user artist map: the countries of a user's top artists, as the top artists stat ranks them."""
from collections import defaultdict

from listenbrainz.clickhouse.query_worker.artists import FIELDS, TIE_BREAKERS
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_ARTIST_COUNTS
from listenbrainz.clickhouse.query_worker.metadata_tables import ARTIST_COUNTRY_CACHE
from listenbrainz.clickhouse.query_worker.top_entities import ENTITY_LIMIT, ranked_entities, refresh_top_entities


# The artist labels, as for top artists, with the country of the artist's MBID. The country lookup reads only
# the batch's artists, so that the join does not hash the whole cache.
LABELS = f"""
    SELECT artist_id, artist_name, mbid, country
      FROM (
        SELECT artist_id, toNullable(min(display_name)) AS artist_name, min(artist_mbid) AS mbid
          FROM {{artist_metadata:Identifier}}
         WHERE artist_id IN (SELECT artist_id FROM entity_counts)
         GROUP BY artist_id
      ) AS names
      ANY LEFT JOIN (
        SELECT toString(artist_mbid) AS mbid, country_code AS country
          FROM {ARTIST_COUNTRY_CACHE.name}
         WHERE isNotNull(country_code) AND artist_mbid IN (
               SELECT toUUIDOrNull(artist_mbid) FROM {{artist_metadata:Identifier}}
                WHERE artist_id IN (SELECT artist_id FROM entity_counts))
      ) AS countries USING (mbid)
"""


def group_by_country(records):
    """Group the ranked artists with a country by that country, ordered as the Spark artist map orders them.

    An artist without metadata has no MBID to place it in a country, so it is left out like an artist of
    unknown country, rather than failing the refresh for every user.
    """
    artists = defaultdict(list)
    for listens, name, mbid, country in records:
        if name and country is not None:
            artists[country].append({"artist_name": name, "artist_mbid": mbid, "listen_count": listens})
    countries = []
    for country, entries in artists.items():
        entries.sort(key=lambda a: (a["listen_count"], a["artist_name"], a["artist_mbid"]), reverse=True)
        countries.append({"country": country, "artist_count": len(entries),
                          "listen_count": sum(a["listen_count"] for a in entries), "artists": entries})
    countries.sort(key=lambda c: (c["artist_count"], c["listen_count"], c["country"]), reverse=True)
    return countries


def ensure_country_cache(client):
    # The metadata cache job creates the cache, which stays empty without a MusicBrainz database.
    client.command(f"CREATE TABLE IF NOT EXISTS {ARTIST_COUNTRY_CACHE.name} ({ARTIST_COUNTRY_CACHE.columns}) "
                   f"ENGINE = MergeTree ORDER BY {ARTIST_COUNTRY_CACHE.order_by}")


def artist_map_rows(client, users, start, end, stats_range, limit=ENTITY_LIMIT):
    ensure_country_cache(client)
    for user_id, records in ranked_entities(client, DAILY_ARTIST_COUNTS, users, start, end, "artist_id",
                                            f"{FIELDS}, country", TIE_BREAKERS, LABELS, limit):
        countries = group_by_country((listens, name, mbid, country)
                                     for _, listens, _, name, mbid, country in records)
        # As in Spark, a user without an artist from a known country has no artist map. During an
        # incremental refresh, the missing row clears an earlier map.
        if countries:
            yield {"user_id": user_id, "data": countries}


def artist_map(stats_ranges=None, incremental=False):
    # The countries come from the metadata cache, which an extended publication would never reread for users
    # without new listens. all_time, whose to_ts moves each day, is therefore rebuilt daily. The other ranges
    # pick up country changes when their period next starts.
    yield from refresh_top_entities("artist_map", stats_ranges, DAILY_ARTIST_COUNTS, artist_map_rows, incremental,
                                    extendable=False)
