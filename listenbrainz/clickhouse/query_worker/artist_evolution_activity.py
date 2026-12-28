"""Per-user listens to their top artists in each time unit of a range, from the live daily recording counts."""
import calendar

from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_RECORDING_COUNTS
from listenbrainz.clickhouse.query_worker.top_entities import query_entity_batches, refresh_top_entities


TOP_ARTISTS = 20

# The time unit of each range, as an SQL expression of the UTC day and a function that labels its value as
# Spark does: weekday and month names, or the day of the month or the year as a number.
WEEKDAY = ("toDayOfWeek(day)", lambda weekday: calendar.day_name[weekday - 1])
DAY_OF_MONTH = ("toDayOfMonth(day)", int)
MONTH = ("toMonth(day)", lambda month: calendar.month_name[month])
YEAR = ("toYear(day)", int)
TIME_UNITS = {
    "week": WEEKDAY, "this_week": WEEKDAY,
    "month": DAY_OF_MONTH, "this_month": DAY_OF_MONTH,
    "quarter": MONTH, "half_yearly": MONTH, "year": MONTH, "this_year": MONTH,
    "all_time": YEAR,
}


def _unit_counts(unit):
    return f"""
        SELECT user_id, {unit} AS unit, recording_id, sum(listen_count) AS listens
          FROM {{{DAILY_RECORDING_COUNTS.name}:Identifier}}
         WHERE user_id IN {{users:Array(UInt32)}} AND day >= {{start:Date}} AND day < {{end:Date}}
         GROUP BY user_id, unit, recording_id
        HAVING listens > 0
    """


# As in Spark, each artist of a recording's MusicBrainz credit counts its listens under the name it is credited
# with, and listens to recordings without a credit in the cache are left out. The credits come from the current
# cache, not the copies in the recording labels, which keep the credit of each recount until their rows merge.
# A recording ID hashes its MBID, so every label row of a recording has the same MBID. The ranking breaks ties
# between artists by name and MBID.
RECORDING_MBIDS = """
    SELECT recording_id, assumeNotNull(any(recording_mbid)) AS mbid FROM {recording_metadata:Identifier}
     WHERE recording_id IN (SELECT recording_id FROM entity_counts) AND isNotNull(recording_mbid)
     GROUP BY recording_id
"""
ALL_ARTIST_UNITS = f"""
    WITH artist_units AS (
        SELECT user_id, unit, toString(artist.artist_mbid) AS artist_mbid, artist.artist_credit_name AS artist_name,
               sum(listens) AS listens
          FROM (
            SELECT user_id, unit, listens, arrayJoin(artists) AS artist
              FROM entity_counts
             INNER JOIN ({RECORDING_MBIDS}) AS mbids USING (recording_id)
             INNER JOIN (
                SELECT recording_mbid AS mbid, artists FROM recording_artist_cache
                 WHERE recording_mbid IN (SELECT mbid FROM ({RECORDING_MBIDS}))
             ) AS credits USING (mbid)
          )
         GROUP BY user_id, unit, artist_mbid, artist_name
    )
"""
ARTIST_UNITS = ALL_ARTIST_UNITS + f"""
    , totals AS (
        SELECT *, sum(listens) OVER (PARTITION BY user_id, artist_mbid, artist_name) AS total FROM artist_units
    )
    SELECT user_id, unit, artist_mbid, artist_name, listens
      FROM totals
   QUALIFY dense_rank() OVER (PARTITION BY user_id ORDER BY total DESC, artist_name DESC, artist_mbid DESC)
           <= {TOP_ARTISTS}
     ORDER BY user_id
"""


def evolution_data(records, label):
    data = [{"time_unit": label(value), "artist_mbid": mbid, "artist_name": name, "listen_count": listens}
            for value, mbid, name, listens in records]
    # Spark sorts the entries in descending order of all their fields.
    data.sort(key=lambda e: (e["time_unit"], e["artist_mbid"], e["artist_name"], e["listen_count"]), reverse=True)
    return data


def artist_evolution_rows(client, users, start, end, stats_range, *, all_artists=False):
    """Format either the usual top artists or every credited artist for Year in Music."""
    unit, label = TIME_UNITS[stats_range]
    query = ALL_ARTIST_UNITS + "SELECT * FROM artist_units ORDER BY user_id" if all_artists else ARTIST_UNITS
    for user_id, records in query_entity_batches(client, users, start, end, _unit_counts(unit), query):
        # As in Spark, a user without a listen to a credited recording has no artist evolution. During an
        # incremental refresh, the missing row clears earlier activity.
        yield {"user_id": user_id, "data": evolution_data((row[1:] for row in records), label)}


def artist_evolution_activity(stats_ranges=None, incremental=False):
    # The credits come from the metadata cache, which an extended publication would never reread for users
    # without new listens. all_time, whose to_ts moves each day, is therefore rebuilt daily. The other ranges
    # pick up credit changes when their period next starts.
    yield from refresh_top_entities("artist_evolution_activity", stats_ranges, DAILY_RECORDING_COUNTS,
                                    artist_evolution_rows, incremental, extendable=False)
