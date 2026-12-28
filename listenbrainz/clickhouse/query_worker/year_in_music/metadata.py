"""Annual reports using MusicBrainz recording and release metadata."""


def total_listening_time(window):
    # Accumulate milliseconds before converting to seconds, including the three-minute fallback.
    for user_id, seconds in window.rows(f"""
        SELECT user_id, sum(plays * ifNull(length, 180000)) / 1000
          FROM {window.plays} ANY LEFT JOIN recording_length_cache USING (recording_mbid)
         GROUP BY user_id
         SETTINGS join_algorithm = 'full_sorting_merge'
    """):
        yield {"user_id": user_id, "data": seconds}


def most_listened_year(window):
    # The YIM client picks the winner from the whole distribution, including pre-1800 releases.
    for user_id, years in window.rows(f"""
        SELECT user_id, sumMap(map(toString(assumeNotNull(first_release_date_year)), plays))
          FROM {window.plays} INNER JOIN release_metadata_cache USING (release_mbid)
         WHERE first_release_date_year IS NOT NULL
         GROUP BY user_id
         SETTINGS join_algorithm = 'full_sorting_merge'
    """):
        yield {"user_id": user_id, "data": years}


def top_genres(window):
    # Each distinct recording contributes one tag vote count per genre, regardless of plays.
    for user_id, genres in window.rows(f"""
        WITH votes AS (
            SELECT recording_mbid, genre, argMin(genre_count, priority) AS weight
              FROM (
                  SELECT *, 1 AS priority FROM recording_genre_cache
                  UNION ALL SELECT *, 2 AS priority FROM release_group_genre_cache
                  UNION ALL SELECT *, 3 AS priority FROM artist_genre_cache
              )
             GROUP BY recording_mbid, genre
        ), totals AS (
            SELECT user_id, genre, sum(weight) AS total
              FROM (
                  SELECT user_id, recording_mbid FROM {window.plays}
                   WHERE recording_mbid IS NOT NULL GROUP BY user_id, recording_mbid
              ) AS recordings
             INNER JOIN votes USING (recording_mbid)
             GROUP BY user_id, genre
        ), ranked AS (
            SELECT user_id, genre, total, toFloat32(100.0 * total / sum(total) OVER (PARTITION BY user_id)) AS pct
              FROM totals
           QUALIFY rank() OVER (PARTITION BY user_id ORDER BY total DESC) <= 25
        )
        SELECT user_id, arrayReverseSort(groupArray(tuple(total AS genre_count, genre, pct AS genre_count_percent)))
          FROM ranked
         GROUP BY user_id
         SETTINGS join_algorithm = 'full_sorting_merge', enable_named_columns_in_function_tuple = 1
    """):
        yield {"user_id": user_id, "data": genres}


def new_releases_of_top_artists(window):
    # Rank complete credits before splitting collaborations. Each artist's five releases
    # are the same for all listeners, so limit them before the join.
    for user_id, releases in window.rows(f"""
        WITH credits AS (
            SELECT user_id, artist_mbids
              FROM {window.plays} WHERE notEmpty(artist_mbids)
             GROUP BY user_id, artist_mbids
             ORDER BY user_id, sum(plays) DESC, artist_mbids
             LIMIT 50 BY user_id
        ), favorites AS (
            SELECT user_id, arrayJoin(artist_mbids) AS artist FROM credits GROUP BY user_id, artist
        ), releases AS (
            SELECT *, arrayJoin(artist_credit_mbids) AS artist,
                   indexOf(['Album', 'EP', 'Single', 'Other', 'Broadcast'], primary_type) AS priority
              FROM release_group_metadata_cache
             WHERE first_release_date_year = {{year:UInt16}}
             ORDER BY artist, priority = 0, priority, toString(release_group_mbid)
             LIMIT 5 BY artist
        )
        SELECT user_id, arraySort(r -> r.release_group_mbid,
               groupUniqArray(tuple(title, artist_credit_name, release_group_mbid, artist_credit_mbids,
                                    artists, caa_id, caa_release_mbid)))
          FROM favorites INNER JOIN releases USING (artist)
         GROUP BY user_id
         SETTINGS enable_named_columns_in_function_tuple = 1
    """):
        yield {"user_id": user_id, "data": releases}


def total_new_artists_discovered(window):
    # Different credits can give one artist multiple internal IDs. Check the first listen by MBID.
    for user_id, count in window.rows("""
        WITH first_plays AS (
            SELECT user_id, artist_id, min(day) AS first_day
              FROM {user_artist_stats_daily:Identifier}
             WHERE day >= makeDate({first:UInt16}, 1, 1) AND day < {end:Date}
             GROUP BY user_id, artist_id
        ), discoveries AS (
            SELECT user_id, artist_mbid
              FROM first_plays
             INNER JOIN (
                 SELECT artist_id, artist_mbid FROM {artist_metadata:Identifier} FINAL
                  WHERE notEmpty(artist_mbid)
             ) AS labels USING (artist_id)
             GROUP BY user_id, artist_mbid
            HAVING min(first_day) >= {start:Date}
        )
        SELECT user_id, count() FROM discoveries GROUP BY user_id
         SETTINGS join_algorithm = 'full_sorting_merge'
    """):
        yield {"user_id": user_id, "data": count}
