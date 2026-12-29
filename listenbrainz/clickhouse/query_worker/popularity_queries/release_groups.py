"""Map editions to groups before counting plays and distinct listeners."""

# A saved group count does not say which editions the listener played. If one moves,
# recount listeners of its former group, including users with no new submissions.
# Negative keys identify individual releases waiting for their first cache hit.
RECOUNT_USERS = """
    SELECT user_id FROM popularity_user_release_group FINAL
     WHERE release_group_id IN (
         SELECT old.release_group_id FROM popularity_saved_group_membership AS old
           ANY LEFT JOIN release_group_membership_cache AS new USING (release_mbid)
          WHERE greatest(old.release_group_id, 0) != ifNull(new.release_group_id, 0)
     )
"""


def observed_releases(incremental) -> str:
    """Resolve all observed releases, keeping a previous negative key until a cache hit."""
    previous = ""
    if incremental:
        previous = """
            UNION ALL
            SELECT release_mbid, release_group_id FROM popularity_saved_group_membership
        """
    return f"""
        ENGINE = MergeTree ORDER BY tuple() AS
        SELECT release_mbid, coalesce(group_id, fallback) AS assigned_id, release_group_mbid
          FROM (
              SELECT release_mbid, minOrNullIf(previous, previous < 0) AS fallback
                FROM (
                    SELECT assumeNotNull(s.release_mbid) AS release_mbid, toInt32(0) AS previous
                      FROM popularity_source AS s WHERE s.release_mbid IS NOT NULL
                    {previous}
                )
               GROUP BY release_mbid
          ) AS seen
          ALL LEFT JOIN (
              SELECT release_mbid, toNullable(release_group_id) AS group_id,
                     toNullable(release_group_mbid) AS release_group_mbid
                FROM release_group_membership_cache
          ) AS known USING (release_mbid)
    """


def membership(client) -> str:
    """Assign a stable negative key to each unresolved release until its group is known."""
    offset = client.command("SELECT greatest(0, -toInt64(min(assigned_id))) FROM popularity_observed_releases") or 0
    return f"""
        ENGINE = MergeTree ORDER BY release_mbid AS
        SELECT release_mbid, assumeNotNull(assigned_id) AS release_group_id, release_group_mbid
          FROM popularity_observed_releases WHERE assigned_id IS NOT NULL
        UNION ALL
        SELECT release_mbid, -accurateCast(rowNumberInAllBlocks() + 1 + {offset}, 'Int32'), NULL
          FROM popularity_observed_releases WHERE assigned_id IS NULL
    """


def group_keys(incremental) -> str:
    # Old group MBIDs are needed to export the removal of the final listen to a group.
    groups = "SELECT release_group_id, release_group_mbid FROM popularity_group_membership"
    if incremental:
        groups += " UNION ALL SELECT release_group_id, release_group_mbid FROM popularity_saved_group_membership"
    return f"""
        ENGINE = MergeTree ORDER BY release_group_id AS
        SELECT DISTINCT release_group_id, assumeNotNull(release_group_mbid) AS release_group_mbid
          FROM ({groups}) WHERE release_group_id > 0
    """


USER_COUNTS = """
    SELECT user_id, assumeNotNull(release_group_id) AS release_group_id, toInt64(count()) AS listen_count
      FROM popularity_input
     WHERE popularity_input.release_group_id IS NOT NULL
     GROUP BY user_id, release_group_id
"""

USER_ARTIST_COUNTS = """
    SELECT user_id, artist_id, assumeNotNull(release_group_id) AS release_group_id, toInt64(count()) AS listen_count
      FROM popularity_input
     ARRAY JOIN artist_ids AS artist_id
     WHERE popularity_input.release_group_id IS NOT NULL
     GROUP BY user_id, artist_id, release_group_id
"""
