"""Compare listen identities and incarnations in an explicit inclusive user range."""
from contextlib import closing
from hashlib import sha256
from struct import Struct
from uuid import UUID

from sqlalchemy import create_engine, text

from listenbrainz.clickhouse.ingestion.storage import EFFECTIVE
from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection

# Pack each listen's identity into the same 36 bytes for both databases.
ROW = Struct(">Iq16sq")
PG_QUERY = """
    SELECT user_id, (extract(epoch FROM listened_at) * 1000000)::bigint,
           recording_msid, (extract(epoch FROM created) * 1000000)::bigint
      FROM listen
     WHERE user_id BETWEEN :first AND :last
     ORDER BY user_id, listened_at DESC, recording_msid
"""
# For listens at the same time, sort by canonical UUID text to match PostgreSQL's
# bytewise UUID order. ClickHouse's native UUID order differs.
CH_QUERY = f"""
    SELECT user_id, toUnixTimestamp64Micro(listened_at), recording_msid, toUnixTimestamp64Micro(created)
      FROM {EFFECTIVE} WHERE user_id BETWEEN {{first:UInt32}} AND {{last:UInt32}}
     ORDER BY user_id, listened_at DESC, toString(recording_msid)
"""


def _digest(rows):
    """Return the listen count and SHA-256 digest of the packed identities in query order."""
    digest = sha256()
    count = 0
    for user, played, msid, created in rows:
        uid = msid if isinstance(msid, UUID) else UUID(msid)
        digest.update(ROW.pack(user, played, uid.bytes, created))
        count += 1
    return count, digest.hexdigest()


def verify_range(config, first_user, last_user):
    """Stream each store once. A cutover comparison requires equally fenced inputs."""
    if (type(first_user) is not int or type(last_user) is not int
            or not 0 <= first_user <= last_user < 2**31):
        raise ValueError("Expected an inclusive range of nonnegative PostgreSQL integer user IDs")

    bounds = {"first": first_user, "last": last_user}
    source_uri = config.get("CLICKHOUSE_BACKFILL_DATABASE_URI") or config["SQLALCHEMY_LISTENS_URI"]
    engine = create_engine(source_uri)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            with connection.execute(text(PG_QUERY).execution_options(yield_per=4096), bounds) as source:
                source_count, source_digest = _digest(source)
    finally:
        engine.dispose()

    with closing(ClickHouseConnection.from_config().connect(send_receive_timeout=7200)) as client:
        with client.query_rows_stream(CH_QUERY, parameters=bounds,
                                      settings={"max_bytes_before_external_sort": 64 * 1024**2}) as effective:
            clickhouse_count, clickhouse_digest = _digest(effective)
    return {
        "first_user": first_user, "last_user": last_user,
        "source_count": source_count, "source_digest": source_digest,
        "clickhouse_count": clickhouse_count, "clickhouse_digest": clickhouse_digest,
        "matches": source_count == clickhouse_count and source_digest == clickhouse_digest,
    }
