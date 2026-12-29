"""Aggregate the current per-user contributions and resolve integer IDs to MBIDs."""


def totals_query(fields, source, incremental=False):
    keys = ", ".join(f"{field}_id" for field in fields)
    if incremental:
        # A change of listeners can leave both totals unchanged. Seed each changed key
        # with zero so a key that lost its last listener still produces a deletion.
        source = f"""(
            WITH changed AS (
                SELECT {keys} FROM popularity_changes
                 GROUP BY {keys}
                HAVING sum(previous) != sum(current) OR countIf(previous > 0) != countIf(current > 0)
            )
            SELECT {keys}, listen_count FROM {source} WHERE ({keys}) IN (SELECT {keys} FROM changed)
            UNION ALL
            SELECT {keys}, toInt64(0) AS listen_count FROM changed
        )"""

    mbids = ", ".join(f"{field}_mbid" for field in fields)
    joins = " ".join(f"ALL INNER JOIN popularity_{field}_keys USING ({field}_id)" for field in fields)
    return f"""
        SELECT {mbids}, total_listen_count, total_user_count
          FROM (
              SELECT {keys}, sum(listen_count) AS total_listen_count, countIf(listen_count > 0) AS total_user_count
                FROM {source}
               GROUP BY {keys}
          ) AS counts
          {joins}
    """
