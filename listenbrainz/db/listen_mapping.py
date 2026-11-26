"""Listen mapping and recording lookups for ClickHouse ingestion and the Labs API."""

import re

from unidecode import unidecode


# can't use coalesce with the listen's own data here because we want all listen data or all mapping data to be used
# for a given listen, coalesce mapping data with listen data can yield values from different sources for same listen.
LISTEN_MAPPING_QUERY = """
      WITH listens (user_id, recording_msid) AS (
            SELECT *
              FROM unnest(CAST(:user_ids AS INTEGER[]), CAST(:recording_msids AS UUID[]))
      ), listen_with_mbid AS (
            SELECT l.user_id
                 , l.recording_msid
                 -- prefer to use user specified mapping, then mbid mapper's mapping, finally other user's specified mappings
                 , COALESCE(user_mm.recording_mbid, mm.recording_mbid, other_mm.recording_mbid) AS m_recording_mbid
                 , mm.check_again IS NULL OR mm.check_again <= now() OR mm.last_updated = 'epoch' AS lookup_due
              FROM listens l
         LEFT JOIN mapping.mbid_mapping mm
                ON l.recording_msid = mm.recording_msid
         LEFT JOIN mapping.mbid_manual_mapping user_mm
                ON l.recording_msid = user_mm.recording_msid
               AND user_mm.user_id = l.user_id
         LEFT JOIN mapping.mbid_manual_mapping_top other_mm
                ON l.recording_msid = other_mm.recording_msid
      )     SELECT l.user_id
                 , l.recording_msid::TEXT
                 , l.m_recording_mbid::TEXT
                 , l.m_recording_mbid IS NULL AND l.lookup_due AS search_missing
                 , (artist_data->'artist_credit_id')::INT AS artist_credit_id
                 , mbc.artist_mbids::TEXT[] AS m_artist_credit_mbids
                 , mbc.artist_data->>'name' AS m_artist_name
                 , mbc.release_mbid::TEXT AS m_release_mbid
                 , mbc.release_data->>'name' AS m_release_name
                 , mbc.recording_data->>'name' AS m_recording_name
              FROM listen_with_mbid l
         LEFT JOIN mapping.mb_metadata_cache mbc
                ON l.m_recording_mbid = mbc.recording_mbid
"""

# The table is a constant chosen by the lookup implementation.
RECORDING_LOOKUP_QUERY = """
                SELECT artist_credit_name
                     , artist_credit_id
                     , artist_mbids::TEXT[]
                     , release_name
                     , release_mbid
                     , recording_name
                     , recording_mbid::TEXT
                     , combined_lookup
                  FROM {table}
                 WHERE combined_lookup = ANY({lookup_param})
"""


def normalize_lookup(credit_and_recording):
    """Match the normalization used by canonical_musicbrainz_data.combined_lookup."""
    return unidecode(re.sub(r"\W+", "", credit_and_recording).lower())
