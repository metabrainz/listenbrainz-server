"""Stage Year in Music reports and swap the annual table on the end message."""

import orjson
from psycopg2.extras import execute_values
from psycopg2.sql import SQL, Identifier

from listenbrainz.clickhouse.yim_messages import validate_year
from listenbrainz.db import listens as listens_db


def _table(message):
    year = message["year"]
    validate_year(year)
    return f"clickhouse_year_in_music_{year}"


def handle_start(message):
    staging = Identifier("statistics", _table(message) + "_tmp")
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        cursor.execute(SQL("DROP TABLE IF EXISTS {}").format(staging))
        cursor.execute(SQL("CREATE TABLE {} (user_id INTEGER PRIMARY KEY, data JSONB NOT NULL)").format(staging))


def _documents(stat, rows):
    for row in rows:
        document = {stat: row["data"]}
        if "count" in row:
            document[f"total_{stat.removeprefix('top_')}_count"] = row["count"]
        yield row["user_id"], orjson.dumps(document).decode()


def handle_batch(message):
    staging = Identifier("statistics", _table(message) + "_tmp")
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        execute_values(cursor, SQL("""
            INSERT INTO {} AS yim VALUES %s
            ON CONFLICT (user_id) DO UPDATE SET data = yim.data || EXCLUDED.data
        """).format(staging), _documents(message["stat"], message["data"]))


def handle_end(message):
    table = _table(message)
    staging = Identifier("statistics", table + "_tmp")
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        cursor.execute(SQL("DROP TABLE IF EXISTS {}").format(Identifier("statistics", table)))
        cursor.execute(SQL("ALTER TABLE {} RENAME TO {}").format(staging, Identifier(table)))
