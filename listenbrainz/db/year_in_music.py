import smtplib
from collections import defaultdict
from email.message import EmailMessage
from email.utils import make_msgid

import psycopg2
import orjson
from flask import current_app, render_template
from psycopg2.extras import execute_values
from psycopg2.sql import SQL, Literal, Identifier
from sqlalchemy import text

from listenbrainz.db.model.user_timeline_event import NotificationMetadata
from listenbrainz.db import listens as listens_db
from listenbrainz.db.user import get_all_usernames
from listenbrainz.db.user_timeline_event import create_user_notification_event

# Year in Music data element defintions
#
# The following keys are being used to populate the data JSONB element of the year_in_music table:
#
# day_of_week
# listens_per_day
# most_listened_year
# artist_evolution_activity
# genre_activity
# most_prominent_color
# new_releases_of_top_artists
# playlist-top-discoveries-for-year-playlists
# playlist-top-missed-recordings-for-year-playlists
# playlist-top-new-recordings-for-year-playlists
# playlist-top-recordings-for-year-playlists
# similar_users
# top_artists
# top_recordings
# top_releases
# top_releases_coverart
# total_listen_count

LAST_FM_FOUNDING_YEAR = 2002


def get_max_year() -> int:
    """Return the latest published Year in Music year."""
    return current_app.config["MAX_YEAR_IN_MUSIC_YEAR"]


def is_year_available(year: int) -> bool:
    return LAST_FM_FOUNDING_YEAR <= year <= get_max_year()


def get(user_id, year: int, legacy: bool = False):
    """ Get year in music data for requested user """
    if not is_year_available(year):
        return None

    table = "year_in_music_" + str(year)
    if legacy:
        table = "legacy_" + table
    qualified_table = "statistics." + table

    with listens_db.engine.connect() as connection:
        result = connection.execute(
            text("SELECT data FROM " + qualified_table + " WHERE user_id = :user_id"),
            {"user_id": user_id}
        )
        row = result.fetchone()
        return row.data if row else None


def insert(key, year, data, cast_to_jsonb):
    table = "year_in_music_" + str(year) + "_tmp"
    connection = listens_db.engine.raw_connection()
    query = SQL("""
        INSERT INTO {table} AS yim
                    (VALUES %s)
        ON CONFLICT (user_id)
      DO UPDATE SET data = COALESCE(yim.data, '{{}}'::jsonb) || EXCLUDED.data
    """).format(table=Identifier("statistics", table), key=Literal(key))
    if cast_to_jsonb:
        template = f"(%s, jsonb_build_object('{key}', %s::jsonb))"
    else:
        template = f"(%s, jsonb_build_object('{key}', %s))"
    try:
        with connection.cursor() as cursor:
            execute_values(cursor, query, data, template)
        connection.commit()
    except psycopg2.errors.OperationalError:
        connection.rollback()
        current_app.logger.error(f"Error while inserting {key}:", exc_info=True)


def insert_light(key, year, data):
    table = "year_in_music_" + str(year) + "_tmp"
    connection = listens_db.engine.raw_connection()
    query = SQL("""
        INSERT INTO {table} AS yim
             SELECT user_id::int
                  , jsonb_build_object({key}, value) AS data
               FROM jsonb_each(%s::jsonb) AS t(user_id, value)
        ON CONFLICT (user_id)
      DO UPDATE SET data = COALESCE(yim.data, '{{}}'::jsonb) || EXCLUDED.data
    """).format(table=Identifier("statistics", table), key=Literal(key))
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, (data,))
        connection.commit()
    except psycopg2.errors.OperationalError:
        connection.rollback()
        current_app.logger.error(f"Error while inserting {key}:", exc_info=True)


def insert_heavy(key, year, data):
    insert(key, year, [(user["user_id"], orjson.dumps(user["data"]).decode("utf-8")) for user in data], True)


def insert_similar_users(year, data):
    user_ids = get_all_usernames()

    similar_user_data = [
        {
            "user_id": int(user_id),
            "data": {
                user_ids[int(other_user_id)]: score
                for other_user_id, score in similar_users.items()
                if int(other_user_id) in user_ids
            }
        }
        for user_id, similar_users in data.items()
    ]

    insert_heavy("similar_users", year, similar_user_data)


def insert_top_stats(entity, year, data):
    insert_heavy(f"top_{entity}", year, [
        {"user_id": user["user_id"], "data": user[entity]}
        for user in data
    ])
    insert(f"total_{entity}_count", year, [
        (user["user_id"], user[f"{entity}_count"])
        for user in data
    ], False)


def create_yim_table(year):
    """ Create a new year in music unlogged table for the specified year """
    table = "statistics.year_in_music_" + str(year) + "_tmp"
    drop_sql = "DROP TABLE IF EXISTS " + table
    create_sql = """
        CREATE UNLOGGED TABLE """ + table + """ (
            user_id INTEGER NOT NULL PRIMARY KEY,
            data JSONB NOT NULL
        )
    """
    with listens_db.engine.begin() as connection:
        connection.execute(text(drop_sql))
        connection.execute(text(create_sql))


def populate_yim_cover_table(connection, year, table):
    """ Populate year_in_music_cover table with the topmost album cover for each user.

    For each user with YIM data for the given year, find the first release group
    that has caa_id and caa_release_mbid. If none found, use NULL for both.
    """
    delete_query = text("""
        DELETE FROM statistics.year_in_music_cover WHERE year = :year
    """)

    # Query to extract the first release group with cover art for each user
    # Uses LATERAL join to find the first matching entry in the top_release_groups array
    insert_query = text("""
        INSERT INTO statistics.year_in_music_cover (user_id, year, caa_id, caa_release_mbid)
        SELECT
            yim.user_id,
            :year AS year,
            (cover_info->>'caa_id')::BIGINT AS caa_id,
            (cover_info->>'caa_release_mbid')::UUID AS caa_release_mbid
        FROM """ + table + """ yim
        LEFT JOIN LATERAL (
            SELECT elem AS cover_info
              FROM jsonb_array_elements(yim.data->'top_release_groups') WITH ORDINALITY AS t(elem, ord)
             WHERE elem->>'caa_id' IS NOT NULL
               AND elem->>'caa_release_mbid' IS NOT NULL
          ORDER BY ord
             LIMIT 1
        ) cover ON true
    """)

    connection.execute(delete_query, {"year": year})
    connection.execute(insert_query, {"year": year})


def get_yim_covers_for_user(user_id):
    """ Get all year in music cover data for a user.

    Returns a list of dicts with year, caa_id, and caa_release_mbid for each year.
    """
    query = text("""
        SELECT year, caa_id, caa_release_mbid
          FROM statistics.year_in_music_cover
         WHERE user_id = :user_id
           AND year <= :max_year
      ORDER BY year DESC
    """)

    with listens_db.engine.connect() as connection:
        result = connection.execute(query, {"user_id": user_id, "max_year": get_max_year()})
        return [
            {
                "year": row.year,
                "cover_art": {
                    "caa_id": row.caa_id,
                    "caa_release_mbid": row.caa_release_mbid,
                },
            }
            for row in result.fetchall()
        ]


def swap_yim_tables(year):
    """ Swap the year in music tables """
    table_without_schema = "year_in_music_" + str(year)
    table = "statistics." + table_without_schema
    tmp_table = table + "_tmp"

    drop_sql = "DROP TABLE IF EXISTS " + table
    rename_sql = "ALTER TABLE IF EXISTS " + tmp_table + " RENAME TO " + table_without_schema
    logged_sql = "ALTER TABLE IF EXISTS " + table + " SET LOGGED"
    vacuum_sql = "VACUUM ANALYZE " + tmp_table
    with listens_db.engine.connect() as connection:
        connection.connection.set_isolation_level(0)
        connection.execute(text(vacuum_sql))

        populate_yim_cover_table(connection, year, tmp_table)

    with listens_db.engine.begin() as connection:
        connection.execute(text(drop_sql))
        connection.execute(text(rename_sql))
        connection.execute(text(logged_sql))


def send_mail(subject, to_name, to_email, content, html, logo, logo_cid, filename):
    if not to_email:
        return

    message = EmailMessage()
    message["From"] = f"ListenBrainz <noreply@{current_app.config['MAIL_FROM_DOMAIN']}>"
    message["To"] = f"{to_name} <{to_email}>"
    message["Subject"] = subject

    message.set_content(content)
    message.add_alternative(html, subtype="html")

    message.get_payload()[1].add_related(
        logo, 'image', 'png', cid=logo_cid, filename=filename)
    if current_app.config["TESTING"]:  # Not sending any emails during the testing process
        return

    with smtplib.SMTP(current_app.config["SMTP_SERVER"], current_app.config["SMTP_PORT"]) as server:
        server.send_message(message)

    current_app.logger.info("Email sent to %s", to_name)


def sanitize_username(username):
    username.replace('\\','\\\\')
    username.replace('"','\\"')
    return f'"{username}"'


def notify_yim_users(db_conn, listens_conn, year):
    if not 2021 <= year <= get_max_year():
        return None

    logo_cid = make_msgid()
    with open("/static/img/year-in-music/yim-email-header.png", "rb") as img:
        logo = img.read()

    table = "statistics.year_in_music_" + str(year)

    result = listens_conn.execute(text("SELECT user_id FROM " + table + " WHERE data IS NOT NULL"))
    user_ids = [row.user_id for row in result.fetchall()]

    result = db_conn.execute(
        text('SELECT id AS user_id, email, musicbrainz_id FROM "user" WHERE id = ANY(:user_ids)'),
        {"user_ids": user_ids}
    )
    rows = result.fetchall()

    for row in rows:
        # cannot use url_for because we do not set SERVER_NAME and
        # a request_context will not be available in this script.
        base_url = "https://listenbrainz.org"
        link_to_year_in_music = f"{base_url}/user/{row.musicbrainz_id}/year-in-music/{year}/"
        params = {
            "user_name": row.musicbrainz_id,
            "year": year,
            "link_to_year_in_music": link_to_year_in_music,
            "logo_cid": logo_cid[1:-1]
        }

        try:
            send_mail(
                subject=f"Year In Music {year}",
                content=render_template("emails/year_in_music.txt", **params),
                to_email=row.email,
                to_name=sanitize_username(row.musicbrainz_id),
                html=render_template("emails/year_in_music.html", **params),
                logo_cid=logo_cid,
                logo=logo,
                filename="yim-email-header.png"
            )
        except Exception:
            current_app.logger.error("Could not send YIM email to %s", row.musicbrainz_id, exc_info=True)

        # create timeline event too
        timeline_message = f'ListenBrainz\' very own retrospective on {year} has just dropped: Check out ' \
                           f'your own <a href="{link_to_year_in_music}">Year in Music</a> now!'
        metadata = NotificationMetadata(creator="troi-bot", message=timeline_message)
        create_user_notification_event(db_conn, row.user_id, metadata)

    return None


def process_genre_data(yim_top_genre: list, data: list, user_name: str):
    if not yim_top_genre or not data:
        return {}

    yim_data_dict = {genre["genre"]: genre["genre_count"] for genre in yim_top_genre}

    adj_matrix = defaultdict(list)
    is_head = defaultdict(lambda: True)
    id_name_map = {}
    parent_map = defaultdict(lambda: None)

    for row in data:
        genre_id = row["genre_gid"]
        is_head[genre_id]
        id_name_map[genre_id] = row.get("genre")

        subgenre_id = row["subgenre_gid"]
        if subgenre_id:
            is_head[subgenre_id] = False
            id_name_map[subgenre_id] = row.get("subgenre")
            parent_map[subgenre_id] = genre_id
            adj_matrix[genre_id].append(subgenre_id)
        else:
            adj_matrix[genre_id] = []

    visited = set()
    root_nodes = [node for node in is_head if is_head[node]]

    def create_node(id):
        if id in visited:
            return None
        visited.add(id)

        genre_count = yim_data_dict.get(id_name_map[id], 0)
        children = []

        for sub_genre in sorted(adj_matrix[id]):
            child_node = create_node(sub_genre)
            if isinstance(child_node, list):
                children.extend(child_node)
            elif child_node is not None:
                children.append(child_node)

        if genre_count == 0:
            if len(children) == 0:
                return None
            return children

        node = {"id": id, "name": id_name_map[id], "children": children, "loc": genre_count}

        if len(children) == 0:
            del node["children"]

        return node

    output = []
    for root_node in root_nodes:
        node = create_node(root_node)
        if isinstance(node, list):
            output.extend(node)
        elif node is not None:
            output.append(node)

    return {
        "name": user_name,
        "color": "transparent",
        "children": output
    }
