"""Sitewide rankings from daily counts. Cap each listener's contribution over the whole range."""
from listenbrainz.clickhouse.query_worker.artist_map import ensure_country_cache, group_by_country
from listenbrainz.clickhouse.query_worker.era_activity import FIRST_YEAR
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import (
    DAILY_ARTIST_COUNTS, DAILY_RELEASE_GROUP_COUNTS,
)
from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.release_groups import LABELS as GROUP_LABELS
from listenbrainz.clickhouse.query_worker.top_entities import ENTITY_LIMIT


USER_LIMIT = 500
DAYS = "day >= {start:Date} AND day < {end:Date}"


def _ranked(client, fields, order, *, source="sitewide_totals", require_artist=False):
    # Spark rejects empty artist names only after the limit and deducts only those rows from the total.
    valid = "notEmpty(artist_name)" if require_artist else "true"
    return client.query(f"""
        WITH {valid} AS valid
        SELECT (SELECT count() FROM sitewide_totals) - countIf(NOT valid) AS count,
               groupArrayIf(tuple(*), valid) AS data
          FROM (
              SELECT {fields} FROM {source}
               ORDER BY listen_count DESC, {order}
               LIMIT {ENTITY_LIMIT}
          )
         SETTINGS enable_named_columns_in_function_tuple = 1
    """, query_formats={"UUID": "string"}).first_item


# A cache refresh can leave the same artist under both a MusicBrainz ID and fallback hashes, which
# keep the submitted credit as their name. Look up the current canonical name by MBID and combine the
# IDs before capping each listener. As in Spark, an MBID that is not in the cache keeps a row for each
# submitted name.
ARTISTS = f"""
    ENGINE = MergeTree ORDER BY tuple() AS
    WITH user_counts AS (
        SELECT user_id, artist_mbid AS mbid, lowerUTF8(coalesce(canonical_name, display_name)) AS name_key,
               min((artist_id, coalesce(canonical_name, display_name))) AS label, sum(plays) AS user_plays
          FROM (
              SELECT user_id, artist_id, sum(listen_count) AS plays
                FROM {{{DAILY_ARTIST_COUNTS.name}:Identifier}} WHERE {DAYS}
               GROUP BY user_id, artist_id
          ) AS counts
          ANY LEFT JOIN (
              SELECT artist_id, display_name, artist_mbid, true AS matched FROM {{artist_metadata:Identifier}} FINAL
          ) AS labels USING (artist_id)
          ANY LEFT JOIN (
              SELECT toString(artist_mbid) AS artist_mbid, toNullable(artist_name) AS canonical_name
                FROM artist_metadata_cache
          ) AS canonical USING (artist_mbid)
         WHERE NOT throwIf(matched = 0, 'Missing artist metadata for a counted artist')
         GROUP BY user_id, mbid, name_key
    )
    SELECT sum(least(user_plays, {USER_LIMIT})) AS listen_count, min(label).2 AS artist_name,
           nullIf(mbid, '') AS artist_mbid
      FROM user_counts
     GROUP BY mbid, name_key
"""
ARTIST_ORDER = "artist_name DESC, artist_mbid DESC NULLS LAST"


def _artists(client):
    return _ranked(client, "listen_count, artist_name, artist_mbid", ARTIST_ORDER, require_artist=True)


def _artist_map(client):
    # Spark ranks only artists with an MBID for the map, then drops those without a country.
    ensure_country_cache(client)
    artists = client.query(f"""
        SELECT listen_count, artist_name, artist_mbid FROM sitewide_totals WHERE artist_mbid IS NOT NULL
         ORDER BY listen_count DESC, {ARTIST_ORDER} LIMIT {ENTITY_LIMIT}
    """).result_rows
    countries = dict(client.query("""
        SELECT toString(artist_mbid), country_code FROM artist_country_cache
         WHERE artist_mbid IN {artists:Array(UUID)}
    """, parameters={"artists": [mbid for _, _, mbid in artists]}).result_rows)
    rows = ((plays, name, mbid, countries.get(mbid)) for plays, name, mbid in artists)
    return {"data": group_by_country(rows)}


# Keep uncapped plays for era activity, which counts every listen to a matched release group.
GROUPS = f"""
    ENGINE = MergeTree ORDER BY tuple() AS
    SELECT release_group_id, sum(least(plays, {USER_LIMIT})) AS listen_count, sum(plays) AS uncapped
      FROM (
          SELECT user_id, release_group_id, sum(listen_count) AS plays
            FROM {{{DAILY_RELEASE_GROUP_COUNTS.name}:Identifier}} WHERE {DAYS}
           GROUP BY user_id, release_group_id
      )
     GROUP BY release_group_id
"""
CREDIT_ORDER = "artist_name DESC, arrayMap(id -> toString(id), artist_mbids) DESC"


def _release_groups(client):
    # Only the contenders need labels. Keep ties at the cutoff until their names break the tie.
    candidates = f"""
        ENGINE = MergeTree ORDER BY release_group_id AS
        SELECT release_group_id, listen_count FROM sitewide_totals
         ORDER BY listen_count DESC LIMIT {ENTITY_LIMIT} WITH TIES
    """
    with temporary_table(client, "entity_counts", candidates):
        return _ranked(
            client, "listen_count, title AS release_group_name, "
                    "if(release_group_id.1, toString(release_group_id.2), NULL) AS release_group_mbid, "
                    "credit AS artist_name, mbids AS artist_mbids, cover_id AS caa_id, "
                    "cover_mbid AS caa_release_mbid",
            f"release_group_name DESC, release_group_mbid DESC NULLS LAST, {CREDIT_ORDER}",
            source=f"""entity_counts ANY LEFT JOIN ({GROUP_LABELS}) AS labels USING (release_group_id)
                       WHERE NOT throwIf(isNull(title), 'Missing release group metadata')""")


def _era_activity(client):
    result = client.query(f"""
        SELECT assumeNotNull(first_release_date_year) AS year, sum(uncapped) AS listen_count
          FROM (SELECT release_group_id.2 AS release_group_mbid, uncapped
                  FROM sitewide_totals WHERE release_group_id.1) AS groups
         INNER JOIN release_group_metadata_cache USING (release_group_mbid)
         WHERE first_release_date_year >= {FIRST_YEAR}
         GROUP BY year ORDER BY year
    """)
    return {"data": list(result.named_results())}


TOTALS_REPORTS = (
    (ARTISTS, {"artists": _artists, "artist_map": _artist_map}),
    (GROUPS, {"release_groups": _release_groups, "era_activity": _era_activity}),
)


# Recording IDs distinguish spellings, and a release can have many recordings. Combine them for each
# listener before applying the cap. The smallest spelling among surviving listens supplies the display names.
RECORDINGS = f"""
    ENGINE = MergeTree ORDER BY tuple() AS
    WITH user_counts AS (
        SELECT user_id, min((track_name, artist_name, release_name)) AS spelling,
               recording_mbid, artist_mbids, release_mbid, sum(plays) AS user_plays
          FROM {{source}}
         GROUP BY user_id, lowerUTF8(track_name), recording_mbid, lowerUTF8(artist_name), artist_mbids,
                  lowerUTF8(release_name), release_mbid
    )
    SELECT sum(least(user_plays, {USER_LIMIT})) AS listen_count, min(spelling) AS names,
           recording_mbid, artist_mbids, release_mbid
      FROM user_counts
     GROUP BY lowerUTF8(spelling.1), recording_mbid, lowerUTF8(spelling.2), artist_mbids,
              lowerUTF8(spelling.3), release_mbid
"""


RELEASES = f"""
    ENGINE = MergeTree ORDER BY tuple() AS
    WITH editions AS (
        SELECT user_id, release_mbid, plays,
               if(matched, title, release_name) AS album,
               if(matched, album_artist_name, artist_name) AS credit,
               if(matched, artist_credit_mbids, artist_mbids) AS mbids
          FROM {{source}}
          ANY LEFT JOIN (
              SELECT release_mbid, release_name AS title, album_artist_name, artist_credit_mbids, true AS matched
                FROM release_metadata_cache
          ) AS releases USING (release_mbid)
         WHERE notEmpty(album)
    ), user_counts AS (
        SELECT user_id, min((album, credit)) AS spelling, release_mbid, mbids, sum(plays) AS user_plays
          FROM editions
         GROUP BY user_id, lowerUTF8(album), release_mbid, lowerUTF8(credit), mbids
    )
    SELECT sum(least(user_plays, {USER_LIMIT})) AS listen_count, min(spelling) AS names,
           release_mbid, mbids AS artist_mbids
      FROM user_counts
     GROUP BY lowerUTF8(spelling.1), release_mbid, lowerUTF8(spelling.2), mbids
"""


def _add_covers(client, report):
    # Both rankings use the current release cover. Look it up only for the published rows.
    releases = [row["release_mbid"] for row in report["data"] if row["release_mbid"]]
    covers = client.query("""
        SELECT release_mbid, caa_id, caa_release_mbid FROM release_metadata_cache
         WHERE release_mbid IN {releases:Array(UUID)}
    """, parameters={"releases": releases}, query_formats={"UUID": "string"})
    by_release = {mbid: (caa, cover) for mbid, caa, cover in covers.result_rows}
    for row in report["data"]:
        row["caa_id"], row["caa_release_mbid"] = by_release.get(row["release_mbid"], (None, None))
    return report


def _recordings(client, source):
    with temporary_table(client, "sitewide_totals", RECORDINGS.format(source=source)):
        ranking = _ranked(
            client,
            "listen_count, names.1 AS track_name, recording_mbid, names.2 AS artist_name, artist_mbids, "
            "nullIf(names.3, '') AS release_name, release_mbid",
            f"track_name DESC, toString(recording_mbid) DESC NULLS LAST, {CREDIT_ORDER}, "
            "release_name DESC NULLS LAST, toString(release_mbid) DESC NULLS LAST",
            require_artist=True,
        )
        return _add_covers(client, ranking)


def _releases(client, source):
    with temporary_table(client, "sitewide_totals", RELEASES.format(source=source)):
        ranking = _ranked(
            client,
            "listen_count, names.1 AS release_name, release_mbid, names.2 AS artist_name, artist_mbids",
            f"release_name DESC, toString(release_mbid) DESC NULLS LAST, {CREDIT_ORDER}",
        )
        return _add_covers(client, ranking)


RECORDING_RANKINGS = {
    "recordings": _recordings,
    "releases": _releases,
}
