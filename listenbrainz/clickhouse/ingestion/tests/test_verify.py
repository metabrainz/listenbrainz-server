from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from listenbrainz.clickhouse.ingestion import changes, storage, verify
from listenbrainz.clickhouse.ingestion.tests import IngestionTestCase
from listenbrainz.clickhouse.ingestion.tests.test_listens import backfilled
from listenbrainz.db.listens import create_test_listens_connect_strings


class VerifyListenRangeTest(IngestionTestCase):
    def test_fenced_range_with_ties_and_microsecond_version_difference(self):
        """verify_range compares exactly the listens of its user range, in the same order on both sides.

        A schema of its own stands in for the backfill source. User 10 has two listens played at the same
        time, ordered by their msids, which ClickHouse's native UUID order sorts differently from
        PostgreSQL: the range matches only if both sides are sorted alike. User 12 is only in the source,
        so a range without it matches and a range with it does not. Moving a listen's creation time by a
        microsecond keeps the counts equal but changes the digest: a resubmitted listen is another listen.
        """
        source = make_url(create_test_listens_connect_strings()["DB_CONNECT"])
        engine = create_engine(source)
        self.addCleanup(engine.dispose)
        schema = "verify_" + uuid4().hex
        with engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            conn.exec_driver_sql(f"""
                CREATE TABLE {schema}.listen (
                    user_id integer, listened_at timestamptz, recording_msid uuid, created timestamptz)
            """)

        def cleanup():
            with engine.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        self.addCleanup(cleanup)

        replica = source.update_query_dict({"options": f"-csearch_path={schema}"})
        config = {"CLICKHOUSE_BACKFILL_DATABASE_URI": replica, "SQLALCHEMY_LISTENS_URI": "unused"}
        self.enterContext(patch.object(verify.ClickHouseConnection, "from_config", return_value=self.connection))
        storage.ensure_ingestion_schema(self.client)

        # These UUIDs compare differently under ClickHouse's native UUID ordering.
        msids = (UUID(int=2**127), UUID(int=1), UUID(int=2**80), UUID(int=2**64 - 1))
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        rows = []
        with engine.begin() as conn:
            for user, tick, msid in ((10, 101, msids[0]), (10, 101, msids[1]), (10, 100, msids[2]),
                                     (11, 101, msids[3]), (12, 101, msids[1])):
                played = 1_707_870_123_000_000 + tick
                created = played + 23
                conn.exec_driver_sql(f"INSERT INTO {schema}.listen VALUES (%s, %s, %s, %s)",
                                     (user, epoch + timedelta(microseconds=played), msid,
                                      epoch + timedelta(microseconds=created)))
                if user != 12:
                    rows.append(dict(kind="listen", user_id=user, listened_at_us=played, created_us=created,
                                     recording_msid=str(msid), artist_name="Artist", artist_credit_id=None,
                                     release_mbid=None, release_name=None, recording_mbid=None,
                                     recording_name="Track", artist_credit_mbids=[]))
        changes.store_listens(self.client, [backfilled(row) for row in rows], backfilled=True)
        matching = verify.verify_range(config, 10, 11)
        self.assertEqual(matching["source_count"], 4)
        self.assertEqual(matching["clickhouse_count"], 4)
        self.assertTrue(matching["matches"])
        self.assertFalse(verify.verify_range(config, 10, 12)["matches"])

        with engine.begin() as conn:
            conn.exec_driver_sql(f"UPDATE {schema}.listen SET created = created + interval '1 microsecond' "
                                 "WHERE user_id = 11")
        different = verify.verify_range(config, 10, 11)
        self.assertEqual(different["source_count"], different["clickhouse_count"])
        self.assertNotEqual(different["source_digest"], different["clickhouse_digest"])
        self.assertFalse(different["matches"])
        with self.assertRaises(ValueError):
            verify.verify_range(config, 12, 11)
