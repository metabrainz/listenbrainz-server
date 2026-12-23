"""A recording counts once per listen globally and once per credit for each artist."""

# A redirect shares its target's integer ID. Give the old MBID its own negative key.
CACHE = "recording_length_cache WHERE NOT is_redirect"

OBSERVED_MBIDS = """
    SELECT assumeNotNull(s.recording_mbid) AS recording_mbid
      FROM popularity_source AS s
     WHERE s.recording_mbid IS NOT NULL
     GROUP BY s.recording_mbid
"""

USER_COUNTS = """
    SELECT user_id, assumeNotNull(recording_id) AS recording_id, toInt64(count()) AS listen_count
      FROM popularity_input
     WHERE popularity_input.recording_id IS NOT NULL
     GROUP BY user_id, recording_id
"""

USER_ARTIST_COUNTS = """
    SELECT user_id, artist_id, assumeNotNull(recording_id) AS recording_id, toInt64(count()) AS listen_count
      FROM popularity_input
     ARRAY JOIN artist_ids AS artist_id
     WHERE popularity_input.recording_id IS NOT NULL
     GROUP BY user_id, artist_id, recording_id
"""
