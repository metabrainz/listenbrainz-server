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


def update_flair(db_conn, user_id: int, flair=None, display_preference=None):
    """ Update a user's flair and/or flair display preference.

    Pass flair="" to clear the user's flair, or flair=None to leave it unchanged.
    """
    updates = {}
    if flair is not None:
        updates["flair"] = None if flair == "" else flair
    if display_preference:
        updates["display_preference"] = display_preference

    initial = {
        "flair": updates.get("flair"),
        "display_preference": updates.get("display_preference", "all"),
    }
    db_conn.execute(sqlalchemy.text("""
         INSERT INTO user_setting (user_id, flair)
         VALUES (:user_id, :initial)
    ON CONFLICT (user_id)
      DO UPDATE
            SET flair = (
                    '{"flair": null, "display_preference": "all"}'::jsonb
                    || COALESCE(user_setting.flair, '{}'::jsonb)
                    || CAST(:updates AS jsonb)
                )
    """), {
        "user_id": user_id,
        "initial": json.dumps(initial),
        "updates": json.dumps(updates),
    })
    db_conn.commit()


def get_flair(db_conn, user_id: int):
    """ Retrieve flair settings for the given user """
    result = db_conn.execute(sqlalchemy.text("""
        SELECT flair
          FROM user_setting
         WHERE user_id = :user_id
    """), {"user_id": user_id})
    row = result.mappings().first()
    return row.flair if row else None


def get_all_flairs(db_conn):
    """ Retrieve all flairs for all users """
    query = """
        SELECT musicbrainz_id
             , musicbrainz_row_id
             , flair->>'flair' AS flair
          FROM user_setting us
          JOIN "user" u
            ON u.id = us.user_id
         WHERE flair->>'flair' IS NOT NULL
    """
    result = db_conn.execute(sqlalchemy.text(query))
    return result.all()
