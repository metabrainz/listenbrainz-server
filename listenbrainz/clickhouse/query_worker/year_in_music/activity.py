"""Annual listening activity from the live hourly counts."""


def total_listen_count(window):
    for user_id, total in window.rows("""
        SELECT user_id, sum(listen_count) FROM {hourly_listen_counts:Identifier}
         WHERE day >= {start:Date} AND day < {end:Date}
         GROUP BY user_id
    """):
        yield {"user_id": user_id, "data": total}
