"""Resolve artist credits individually and count every occurrence, including repeated credits."""

OBSERVED_MBIDS = """
    SELECT arrayJoin(artist_credit_mbids) AS artist_mbid
      FROM popularity_source
     GROUP BY artist_mbid
"""

# The input query uses joinGet inside arrayMap to preserve the order and length of each credit.
ARTIST_LOOKUP = """
    ENGINE = Join(ANY, LEFT, artist_mbid) AS
    SELECT artist_mbid, artist_id FROM popularity_artist_keys
"""

USER_COUNTS = """
    SELECT user_id, artist_id, toInt64(count()) AS listen_count
      FROM popularity_input
     ARRAY JOIN artist_ids AS artist_id
     GROUP BY user_id, artist_id
"""
