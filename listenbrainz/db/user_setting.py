import json

import sqlalchemy
from listenbrainz import db
from listenbrainz.db.exceptions import DatabaseException


DEFAULT_TIMEZONE = "UTC"


def get_pg_timezone(db_conn):
    """ Get list of time zones PostgreSQL supports.

    Returns:
        list of tuple('zone_name', 'utc_offset')
    """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT * FROM pg_timezone_names
        ORDER BY name
    """))
    timezones = [(row.name, row.utc_offset) for row in result.fetchall()]
    timezones = standardize_timezone(timezones)
    return timezones


def get(db_conn, user_id: int):
    """ Get user settings with the row ID of the user in the DB.
    Args:
        db_conn: database connection
        user_id (int): the row ID of the user in the DB
    Returns:
        user settings (dict) where
        timezone_name: user selected local timezone, with default value "UTC".
    """
    try:
        result = db_conn.execute(sqlalchemy.text("""
            SELECT timezone_name
            FROM user_setting
            WHERE user_id = :user_id
        """), {
            "user_id": user_id,
        })
        row = result.mappings().first()
        if row:
            row = dict(row)
            if not row["timezone_name"]:
                row["timezone_name"] = DEFAULT_TIMEZONE
            return row
        return {"timezone_name": DEFAULT_TIMEZONE}
    except sqlalchemy.exc.ProgrammingError as err:
        raise DatabaseException("Couldn't get user's setting: %s" % str(err))


def set_timezone(db_conn, user_id: int, timezone_name: str):
    """ Set user's timezone. Update user timezone if the row exists. Otherwise insert a new row.
    Args:
        db_conn: database connection
        user_id (int): the row ID of the user in the DB
        timezone_name (str): the user selected timezone name

    """
    try:
        db_conn.execute(sqlalchemy.text("""
            INSERT INTO user_setting (user_id, timezone_name)
            VALUES (:user_id, :timezone_name)
            ON CONFLICT (user_id)
            DO 
                UPDATE SET timezone_name = :timezone_name
            """), {
            "user_id": user_id,
            "timezone_name": timezone_name,
        })
        db_conn.commit()
    except sqlalchemy.exc.ProgrammingError as err:
        raise DatabaseException("Couldn't update user's timezone: %s" % str(err))


def standardize_timezone(timezones):
    """ Standardize timezone format retrieved by pg for better display 
        E.x., Convert "Africa/Adnodjan (3:00:00)" to "Africa/addis_Ababa (+3:00:00 GMT)"
        Convert "America/Adak (-1day, 15:00:00)" to "America/Adak (-9:00:00 GMT)"
    Args:
        timezones (list): timezones retrieved by pg
    return:
        list of tuples: [(Africa/Abidjan, +0:00:00 GMT), (Africa/addis_Ababa, +3:00:00 GMT),...]

    """
    result = []
    for (name, offset) in timezones:
        if offset.days > -1:
            result.append((name, "+" + str(offset) + " GMT"))
        else:
            result.append((name, str(offset.seconds//3600 - 24) + ":00:00 GMT"))
    return result


def update_troi_prefs(db_conn, user_id: int, export_to_spotify: bool):
    """ Update troi preferences for the given user """
    db_conn.execute(sqlalchemy.text("""
        INSERT INTO user_setting (user_id, troi)
             VALUES (:user_id, jsonb_build_object('export_to_spotify', :export_to_spotify))
        ON CONFLICT (user_id)
          DO UPDATE 
                SET troi = EXCLUDED.troi
    """), {"user_id": user_id, "export_to_spotify": export_to_spotify})
    db_conn.commit()


def get_troi_prefs(db_conn, user_id: int):
    """ Retrieve troi preferences for the given user """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT troi
          FROM user_setting
         WHERE user_id = :user_id
    """), {"user_id": user_id})
    row = result.mappings().first()
    return dict(row) if row else None


def update_brainzplayer_prefs(db_conn, user_id: int, brainzplayer_settings: str):
    """ Update brainzplayer preferences for the given user """
    db_conn.execute(sqlalchemy.text("""
        INSERT INTO user_setting (user_id, brainzplayer)
             VALUES (:user_id, :brainzplayer_settings)
        ON CONFLICT (user_id)
          DO UPDATE
                SET brainzplayer = EXCLUDED.brainzplayer
    """), {"user_id": user_id, "brainzplayer_settings": brainzplayer_settings})
    db_conn.commit()


def get_brainzplayer_prefs(db_conn, user_id: int):
    """ Retrieve brainzplayer preferences for the given user """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT brainzplayer
          FROM user_setting
         WHERE user_id = :user_id
    """), {"user_id": user_id})
    row = result.mappings().first()
    return dict(row) if row else None


def update_flair(db_conn, user_id: int, flair=None, update_flair=True,
                 display_preference=None, update_display_preference=False):
    """ Update a user's flair and/or flair display preference """
    current = get_flair(db_conn, user_id) or {}
    flair_val = flair if update_flair else current.get("flair")
    pref_val = display_preference if update_display_preference else current.get("display_preference", "all")
    if pref_val is None:
        pref_val = "all"

    data = {
        "flair": flair_val,
        "display_preference": pref_val,
    }
    db_conn.execute(sqlalchemy.text("""
         INSERT INTO user_setting (user_id, flair)
         VALUES (:user_id, :flair)
    ON CONFLICT (user_id)
      DO UPDATE
            SET flair = EXCLUDED.flair
    """), {"flair": json.dumps(data), "user_id": user_id})
    db_conn.commit()


def parse_flair_setting(flair_data):
    """ Normalize a stored user_setting.flair value into flair and display_preference keys. """
    if flair_data is None:
        return None
    if isinstance(flair_data, str):
        return {"flair": flair_data, "display_preference": "all"}
    if isinstance(flair_data, dict):
        return {
            "flair": flair_data.get("flair"),
            "display_preference": flair_data.get("display_preference") or "all",
        }
    return None


def get_flair(db_conn, user_id: int):
    """ Retrieve flair settings for the given user """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT flair
          FROM user_setting
         WHERE user_id = :user_id
    """), {"user_id": user_id})
    row = result.mappings().first()
    if not row:
        return None
    return parse_flair_setting(row.flair)


def get_all_flairs(db_conn):
    """ Retrieve all flairs for all users """
    query = """
        SELECT musicbrainz_id
             , musicbrainz_row_id
             , CASE
                 WHEN jsonb_typeof(flair) = 'object' THEN flair->>'flair'
                 ELSE flair #>> '{}'
               END AS flair
          FROM user_setting us
          JOIN "user" u
            ON u.id = us.user_id
         WHERE flair IS NOT NULL
           AND (
             (jsonb_typeof(flair) = 'object' AND flair->>'flair' IS NOT NULL)
             OR (jsonb_typeof(flair) = 'string')
           )
    """
    result = db_conn.execute(sqlalchemy.text(query))
    return result.all()
