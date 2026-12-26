import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone, timedelta
from tempfile import TemporaryDirectory

import orjson
import pyarrow.parquet as pq
from sqlalchemy import text

import listenbrainz.db.user as db_user
from listenbrainz.db import listens as listens_db
from listenbrainz.dumps.exceptions import SchemaMismatchException
from listenbrainz.listenstore import LISTENS_DUMP_SCHEMA_VERSION, LISTEN_MINIMUM_DATE
from listenbrainz.listenstore.dump_listenstore import DumpListenStore, LISTEN_DUMP_COLUMNS, SPARK_PAGE_COLUMNS
from listenbrainz.listenstore.tests.util import create_test_data_for_listenstore, generate_data
from listenbrainz.listenstore.utils import recalculate_all_user_data, delete_listens
from listenbrainz.tests.integration import NonAPIIntegrationTestCase
from listenbrainz.webserver import listenstore_connection, redis_connection


class TestDumpListenStore(NonAPIIntegrationTestCase):

    def setUp(self):
        super(TestDumpListenStore, self).setUp()
        self.ls = listenstore_connection.store
        self.rs = redis_connection._redis
        self.dumpstore = DumpListenStore(self.app)
        self.testuser = db_user.get_or_create(self.db_conn, 1, "test")
        self.testuser_name = self.testuser["musicbrainz_id"]
        self.testuser_id = self.testuser["id"]

    def _create_test_data(self, user_name, user_id, test_data_file_name=None):
        test_data = create_test_data_for_listenstore(user_name, user_id, test_data_file_name)
        self.ls.insert(test_data)
        return len(test_data)

    def _insert_with_created(self, listens):
        """ Insert a batch of listens with 'created' field.
        """
        submit = []
        for listen in listens:
            listened_at, user_id, recording_msid, data = listen.to_db_row()
            submit.append((listened_at, listen.inserted_timestamp, user_id, recording_msid, data))
        listens_db.insert(submit)

    def test_dump_listens(self):
        self._create_test_data(self.testuser_name, self.testuser_id)
        temp_dir = tempfile.mkdtemp()
        dump = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=LISTEN_MINIMUM_DATE,
            end_time=datetime.now(timezone.utc),
            dump_type="full"
        )
        self.assertTrue(os.path.isfile(dump))
        shutil.rmtree(temp_dir)

    def test_spark_dump_with_mapping(self):
        """ Test that the spark dump uses the mapping from the listens db, preferring the user's manual mapping """
        base = 1500000000
        listens = generate_data(self.testuser_id, self.testuser_name, base, 3, base)
        self._insert_with_created(listens)

        mapped_mbid = "2f3d422f-8890-41a1-9762-fbe16f107c31"
        manual_mbid = "2cfad207-3f55-4aec-8120-86cf66e34d59"
        with listens_db.engine.begin() as connection:
            for recording_id, (mbid, name) in enumerate([(mapped_mbid, "Strangers"), (manual_mbid, "Immigrant Song")]):
                connection.execute(text("""
                    INSERT INTO mapping.mb_metadata_cache
                               (recording_mbid, recording_id, artist_mbids, artist_ids, release_mbid, release_id,
                                recording_data, artist_data, tag_data, release_data, dirty)
                        VALUES (:mbid, :id, '{8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11}'::UUID[], '{1}'::INTEGER[],
                                '76df3287-6cda-33eb-8e9a-044b5e15ffdd', 1, :recording_data,
                                '{"name": "Portishead", "artist_credit_id": 204, "artists": []}',
                                '{"artist": [], "recording": [], "release_group": []}',
                                '{"mbid": "76df3287-6cda-33eb-8e9a-044b5e15ffdd", "name": "Dummy"}', 'f')
                """), {"mbid": mbid, "id": recording_id, "recording_data": f'{{"name": "{name}"}}'})
            connection.execute(text("""
                INSERT INTO mapping.mbid_mapping (recording_msid, recording_mbid, match_type)
                     VALUES (:msid_0, :mapped_mbid, 'exact_match'), (:msid_1, :mapped_mbid, 'exact_match')
            """), {"msid_0": listens[0].recording_msid, "msid_1": listens[1].recording_msid, "mapped_mbid": mapped_mbid})
            connection.execute(text("""
                INSERT INTO mapping.mbid_manual_mapping (recording_msid, recording_mbid, user_id)
                     VALUES (:msid, :mbid, :user_id)
            """), {"msid": listens[1].recording_msid, "mbid": manual_mbid, "user_id": self.testuser_id})

        with TemporaryDirectory() as temp_dir:
            archive_path = self.dumpstore.dump_listens_for_spark(
                location=temp_dir,
                dump_id=1,
                dump_type="full",
                start_time=datetime.fromtimestamp(base - 1, timezone.utc),
                end_time=datetime.fromtimestamp(base + 10, timezone.utc),
            )
            with tarfile.open(archive_path) as tar:
                tar.extractall(temp_dir, filter="data")
            parquet_files = [
                os.path.join(root, name)
                for root, _, names in os.walk(temp_dir)
                for name in names if name.endswith(".parquet")
            ]
            rows = [row for file in sorted(parquet_files) for row in pq.read_table(file).to_pylist()]

        rows = {row["recording_msid"]: row for row in rows}
        self.assertEqual(len(rows), 3)

        mapped = rows[listens[0].recording_msid]
        self.assertEqual(mapped["recording_mbid"], mapped_mbid)
        self.assertEqual(mapped["recording_name"], "Strangers")
        self.assertEqual(mapped["artist_name"], "Portishead")
        self.assertEqual(mapped["artist_credit_id"], 204)
        self.assertEqual(mapped["release_name"], "Dummy")
        self.assertEqual(mapped["artist_credit_mbids"], ["8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"])

        manual = rows[listens[1].recording_msid]
        self.assertEqual(manual["recording_mbid"], manual_mbid)
        self.assertEqual(manual["recording_name"], "Immigrant Song")

        unmapped = rows[listens[2].recording_msid]
        self.assertIsNone(unmapped["recording_mbid"])
        self.assertIsNone(unmapped["artist_credit_id"])
        self.assertEqual(unmapped["recording_name"], "Crack Rock")
        self.assertEqual(unmapped["artist_name"], "Frank Ocean")

    def test_spark_dump_prefers_submitted_recording_mbid(self):
        """ Test that the spark dump prefers the recording mbid submitted with the listen over the mbid mapping,
        so that different recordings with the same name are not merged in stats (LB-1775) """
        base = 1500000000
        listens = generate_data(self.testuser_id, self.testuser_name, base, 2, base)
        submitted_mbid = "140ea23f-28fb-4692-8744-e890e65e0fce"
        mapped_mbid = "2f3d422f-8890-41a1-9762-fbe16f107c31"
        listens[0].data["additional_info"]["recording_mbid"] = submitted_mbid
        self._insert_with_created(listens)

        with listens_db.engine.begin() as connection:
            for recording_id, mbid in enumerate([submitted_mbid, mapped_mbid]):
                connection.execute(text("""
                    INSERT INTO mapping.mb_metadata_cache
                               (recording_mbid, recording_id, artist_mbids, artist_ids, release_mbid, release_id,
                                recording_data, artist_data, tag_data, release_data, dirty)
                        VALUES (:mbid, :id, '{8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11}'::UUID[], '{1}'::INTEGER[],
                                '76df3287-6cda-33eb-8e9a-044b5e15ffdd', 1, '{"name": "[untitled]"}',
                                '{"name": "Chuck Person", "artist_credit_id": 204, "artists": []}',
                                '{"artist": [], "recording": [], "release_group": []}',
                                '{"mbid": "76df3287-6cda-33eb-8e9a-044b5e15ffdd", "name": "Eccojams"}', 'f')
                """), {"mbid": mbid, "id": recording_id})
            # the mapper matched both listens to the same recording by name
            connection.execute(text("""
                INSERT INTO mapping.mbid_mapping (recording_msid, recording_mbid, match_type)
                     VALUES (:msid_0, :mapped_mbid, 'exact_match'), (:msid_1, :mapped_mbid, 'exact_match')
            """), {"msid_0": listens[0].recording_msid, "msid_1": listens[1].recording_msid, "mapped_mbid": mapped_mbid})

        with TemporaryDirectory() as temp_dir:
            archive_path = self.dumpstore.dump_listens_for_spark(
                location=temp_dir,
                dump_id=1,
                dump_type="full",
                start_time=datetime.fromtimestamp(base - 1, timezone.utc),
                end_time=datetime.fromtimestamp(base + 10, timezone.utc),
            )
            with tarfile.open(archive_path) as tar:
                tar.extractall(temp_dir, filter="data")
            parquet_files = [
                os.path.join(root, name)
                for root, _, names in os.walk(temp_dir)
                for name in names if name.endswith(".parquet")
            ]
            rows = [row for file in sorted(parquet_files) for row in pq.read_table(file).to_pylist()]

        rows = {row["recording_msid"]: row for row in rows}
        self.assertEqual(rows[listens[0].recording_msid]["recording_mbid"], submitted_mbid)
        self.assertEqual(rows[listens[1].recording_msid]["recording_mbid"], mapped_mbid)

    def test_spark_full_dump_includes_start_time(self):
        """ Test that a spark full dump includes listens listened at exactly the start time, which the API accepts """
        start = int(LISTEN_MINIMUM_DATE.timestamp())
        listens = generate_data(self.testuser_id, self.testuser_name, start, 2, start + 10)
        self._insert_with_created(listens)

        with TemporaryDirectory() as temp_dir:
            archive_path = self.dumpstore.dump_listens_for_spark(
                location=temp_dir,
                dump_id=1,
                dump_type="full",
                start_time=LISTEN_MINIMUM_DATE,
                end_time=datetime.fromtimestamp(start + 20, timezone.utc),
            )
            with tarfile.open(archive_path) as tar:
                tar.extractall(temp_dir, filter="data")
            rows = [
                row
                for root, _, names in os.walk(temp_dir)
                for name in names if name.endswith(".parquet")
                for row in pq.read_table(os.path.join(root, name)).to_pylist()
            ]

        # parquet timestamps are read back without a timezone, in UTC
        self.assertCountEqual(
            [int(row["listened_at"].replace(tzinfo=timezone.utc).timestamp()) for row in rows],
            [start, start + 1]
        )

    def test_incremental_dump(self):
        base = 1500000000
        # generate 5 listens with inserted_ts 1-5
        listens = generate_data(self.testuser_id, self.testuser_name, base-4, 5, base+1)
        self._insert_with_created(listens)
        # generate 5 listens with inserted_ts 6-10
        listens = generate_data(self.testuser_id, self.testuser_name, base+1, 5, base+6)
        self._insert_with_created(listens)
        temp_dir = tempfile.mkdtemp()
        dump_location = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=datetime.fromtimestamp(base + 6, timezone.utc),
            end_time=datetime.fromtimestamp(base + 10, timezone.utc),
            dump_type="incremental"
        )
        self.assertTrue(os.path.isfile(dump_location))

        self.reset_listens_db()
        self.ls.import_listens_dump(dump_location)
        recalculate_all_user_data()

        to_ts = datetime.fromtimestamp(base + 11, timezone.utc)
        listens = self.ls.fetch_listens(user=self.testuser, to_ts=to_ts)
        self.assertEqual(len(listens), 4)
        self.assertEqual(listens[0].ts_since_epoch, base + 5)
        self.assertEqual(listens[1].ts_since_epoch, base + 4)
        self.assertEqual(listens[2].ts_since_epoch, base + 3)
        self.assertEqual(listens[3].ts_since_epoch, base + 2)

        shutil.rmtree(temp_dir)

    def _dump_recording_msids(self, start, end, full_dump, spark):
        columns = SPARK_PAGE_COLUMNS if spark else LISTEN_DUMP_COLUMNS

        def wrap(query):
            if spark:
                return self.dumpstore.spark_dump_query(query, by_created=not full_dump)
            return query

        return [
            row["recording_msid"]
            for pages in self.dumpstore.iter_dump_files(columns, wrap, start, end, full_dump)
            for page in pages
            for row in page
        ]

    def test_consecutive_dump_boundaries(self):
        """ Full and adjacent incremental dumps include each cutoff once, including late imports. """
        base = 1500000000
        # All three listens have old listening dates; the last two are imported after the full cutoff.
        listens = generate_data(self.testuser_id, self.testuser_name, base - 10, 3, base)
        self._insert_with_created(listens)
        self.dumpstore.page_size = 1

        for spark in [False, True]:
            dumped_msids = []
            for index in range(3):
                full_dump = index == 0
                start = LISTEN_MINIMUM_DATE if full_dump else datetime.fromtimestamp(base + index - 1, timezone.utc)
                end = datetime.fromtimestamp(base + index, timezone.utc)
                msids = self._dump_recording_msids(start, end, full_dump, spark)
                with self.subTest(spark=spark, interval=index):
                    self.assertEqual(msids, [listens[index].recording_msid])
                dumped_msids.extend(msids)
            self.assertCountEqual(dumped_msids, [listen.recording_msid for listen in listens])

    def test_time_range_full_dumps(self):
        base = 1500000000
        listens = generate_data(self.testuser_id, self.testuser_name, base + 1, 5, base + 1)  # generate 5 listens with ts 1-5
        self._insert_with_created(listens)
        listens = generate_data(self.testuser_id, self.testuser_name, base + 6, 5, base + 6)  # generate 5 listens with ts 6-10
        self._insert_with_created(listens)
        temp_dir = tempfile.mkdtemp()
        dump_location = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=LISTEN_MINIMUM_DATE,
            end_time=datetime.fromtimestamp(base + 5, timezone.utc),
            dump_type="full"
        )
        self.assertTrue(os.path.isfile(dump_location))

        self.reset_listens_db()
        self.ls.import_listens_dump(dump_location)
        recalculate_all_user_data()

        listens = self.ls.fetch_listens(user=self.testuser, to_ts=datetime.fromtimestamp(base + 11, timezone.utc))
        self.assertEqual(len(listens), 5)
        self.assertEqual(listens[0].ts_since_epoch, base + 5)
        self.assertEqual(listens[1].ts_since_epoch, base + 4)
        self.assertEqual(listens[2].ts_since_epoch, base + 3)
        self.assertEqual(listens[3].ts_since_epoch, base + 2)
        self.assertEqual(listens[4].ts_since_epoch, base + 1)

    def test_dump_excludes_deleted_listens(self):
        """ Test that listens deleted from the listens DB are not dumped """
        self._create_test_data(self.testuser_name, self.testuser_id)
        self.ls.delete_listen(
            datetime.fromtimestamp(1400000050, timezone.utc), self.testuser_id, "c7a41965-9f1e-456c-8b1d-27c0f0dde280"
        )
        delete_listens()
        temp_dir = tempfile.mkdtemp()
        dump_location = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=LISTEN_MINIMUM_DATE,
            end_time=datetime.now(timezone.utc) + timedelta(seconds=60),
            dump_type="full"
        )

        self.reset_listens_db()
        self.ls.import_listens_dump(dump_location)
        recalculate_all_user_data()

        listens = self.ls.fetch_listens(user=self.testuser, to_ts=datetime.fromtimestamp(1400000300, timezone.utc))
        self.assertEqual(len(listens), 4)
        self.assertNotIn(1400000050, [listen.ts_since_epoch for listen in listens])
        self.assertEqual(
            [listen.ts_since_epoch for listen in listens],
            [1400000200, 1400000150, 1400000100, 1400000000]
        )
        shutil.rmtree(temp_dir)

    def test_full_dump_by_partition(self):
        """ Test that a full dump pages through the listens of each partition and writes them to its own file,
            sorted by user and listened_at, newest first """
        users = [self.testuser] + [db_user.get_or_create(self.db_conn, i, f"user_{i}") for i in range(2, 9)]
        for user in users:
            self._create_test_data(user["musicbrainz_id"], user["id"])

        with listens_db.engine.connect() as connection:
            expected_file_count = connection.execute(text("SELECT count(DISTINCT tableoid) FROM listen")).scalar_one()

        # 5 listens per user, so users are split across pages
        self.dumpstore.page_size = 3
        with TemporaryDirectory() as temp_dir:
            dump_location = self.dumpstore.dump_listens(
                location=temp_dir,
                dump_id=1,
                start_time=LISTEN_MINIMUM_DATE,
                end_time=datetime.now(timezone.utc) + timedelta(seconds=60),
                dump_type="full"
            )
            zstd = subprocess.run(["zstd", "--decompress", "--stdout", dump_location], capture_output=True, check=True)
            with tarfile.open(fileobj=io.BytesIO(zstd.stdout)) as tar:
                files = [
                    [orjson.loads(line) for line in tar.extractfile(member)]
                    for member in tar if member.name.endswith(".listens")
                ]

        self.assertEqual(len(files), expected_file_count)
        user_files = {}
        for i, listens in enumerate(files):
            keys = [(listen["user_id"], -listen["timestamp"]) for listen in listens]
            self.assertEqual(keys, sorted(keys))
            for listen in listens:
                user_files.setdefault(listen["user_name"], set()).add(i)
        # every user is dumped, all their listens in one file
        self.assertEqual(set(user_files), {user["musicbrainz_id"] for user in users})
        self.assertTrue(all(len(file_ids) == 1 for file_ids in user_files.values()))
        self.assertEqual(sum(len(listens) for listens in files), 5 * len(users))

    def test_spark_dumps_page_through_listens(self):
        """ Test that the full and incremental spark dumps include every listen once when paging """
        users = [self.testuser] + [db_user.get_or_create(self.db_conn, i, f"user_{i}") for i in range(2, 5)]
        base = 1500000000
        listens = []
        for user in users:
            listens.extend(generate_data(user["id"], user["musicbrainz_id"], base, 5, base))
        self._insert_with_created(listens)
        self.dumpstore.page_size = 3

        with listens_db.engine.connect() as connection:
            expected_full_file_count = connection.execute(text("SELECT count(DISTINCT tableoid) FROM listen")).scalar_one()

        for dump_type in ["full", "incremental"]:
            with TemporaryDirectory() as temp_dir:
                archive_path = self.dumpstore.dump_listens_for_spark(
                    location=temp_dir,
                    dump_id=1,
                    dump_type=dump_type,
                    start_time=datetime.fromtimestamp(base - 1, timezone.utc),
                    end_time=datetime.fromtimestamp(base + 10, timezone.utc),
                )
                with tarfile.open(archive_path) as tar:
                    tar.extractall(temp_dir, filter="data")
                files = [
                    os.path.join(root, name)
                    for root, _, names in os.walk(temp_dir)
                    for name in names if name.endswith(".parquet")
                ]
                rows = []
                user_files = {}
                for filename in files:
                    parquet = pq.ParquetFile(filename)
                    self.assertGreater(parquet.metadata.num_row_groups, 1)
                    file_rows = parquet.read().to_pylist()
                    rows.extend(file_rows)
                    for row in file_rows:
                        user_files.setdefault(row["user_id"], set()).add(filename)
                if dump_type == "full":
                    self.assertEqual(len(files), expected_full_file_count)
                    self.assertTrue(all(len(names) == 1 for names in user_files.values()))
                else:
                    self.assertEqual(len(files), 1)
                    self.assertEqual(os.path.basename(files[0]), "0.parquet")
            self.assertCountEqual(
                [(row["user_id"], row["recording_msid"]) for row in rows],
                [(listen.user_id, listen.recording_msid) for listen in listens],
                dump_type
            )

    def test_import_listens(self):
        self._create_test_data(self.testuser_name, self.testuser_id)
        temp_dir = tempfile.mkdtemp()
        dump_location = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=LISTEN_MINIMUM_DATE,
            end_time=datetime.now(timezone.utc) + timedelta(seconds=60),
            dump_type="full"
        )
        self.assertTrue(os.path.isfile(dump_location))

        self.reset_listens_db()
        self.ls.import_listens_dump(dump_location)
        recalculate_all_user_data()

        to_ts = datetime.fromtimestamp(1400000300, timezone.utc)
        listens = self.ls.fetch_listens(user=self.testuser, to_ts=to_ts)
        self.assertEqual(len(listens), 5)
        self.assertEqual(listens[0].ts_since_epoch, 1400000200)
        self.assertEqual(listens[1].ts_since_epoch, 1400000150)
        self.assertEqual(listens[2].ts_since_epoch, 1400000100)
        self.assertEqual(listens[3].ts_since_epoch, 1400000050)
        self.assertEqual(listens[4].ts_since_epoch, 1400000000)
        shutil.rmtree(temp_dir)

    def test_dump_and_import_listens_escaped(self):
        user = db_user.get_or_create(self.db_conn, 3, 'i have a\\weird\\user, na/me"\n')
        self._create_test_data(user['musicbrainz_id'], user['id'])

        self._create_test_data(self.testuser_name, self.testuser_id)

        temp_dir = tempfile.mkdtemp()
        dump_location = self.dumpstore.dump_listens(
            location=temp_dir,
            dump_id=1,
            start_time=LISTEN_MINIMUM_DATE,
            end_time=datetime.now(tz=timezone.utc) + timedelta(seconds=60),
            dump_type="full"
        )
        self.assertTrue(os.path.isfile(dump_location))

        self.reset_listens_db()
        self.ls.import_listens_dump(dump_location)
        recalculate_all_user_data()

        listens = self.ls.fetch_listens(user=user, to_ts=datetime.fromtimestamp(1400000300, timezone.utc))
        self.assertEqual(len(listens), 5)
        self.assertEqual(listens[0].ts_since_epoch, 1400000200)
        self.assertEqual(listens[1].ts_since_epoch, 1400000150)
        self.assertEqual(listens[2].ts_since_epoch, 1400000100)
        self.assertEqual(listens[3].ts_since_epoch, 1400000050)
        self.assertEqual(listens[4].ts_since_epoch, 1400000000)

        listens = self.ls.fetch_listens(user=self.testuser, to_ts=datetime.fromtimestamp(1400000300, timezone.utc))
        self.assertEqual(len(listens), 5)
        self.assertEqual(listens[0].ts_since_epoch, 1400000200)
        self.assertEqual(listens[1].ts_since_epoch, 1400000150)
        self.assertEqual(listens[2].ts_since_epoch, 1400000100)
        self.assertEqual(listens[3].ts_since_epoch, 1400000050)
        self.assertEqual(listens[4].ts_since_epoch, 1400000000)
        shutil.rmtree(temp_dir)

    # test test_import_dump_many_users is gone -- why are we testing user dump/restore here??

    def create_test_dump(self, temp_dir, archive_name, archive_path, schema_version=None):
        """ Creates a test dump to test the import listens functionality.
        Args:
            archive_name (str): the name of the archive
            archive_path (str): the full path to the archive
            schema_version (int): the version of the schema to be written into SCHEMA_SEQUENCE
                                  if not provided, the SCHEMA_SEQUENCE file is not added to the archive
        Returns:
            the full path to the archive created
        """
        with open(archive_path, 'w') as archive:
            zstd_command = ['zstd', '--compress', '-T4']
            zstd = subprocess.Popen(zstd_command, stdin=subprocess.PIPE, stdout=archive)
            with tarfile.open(fileobj=zstd.stdin, mode='w|') as tar:
                schema_version_path = os.path.join(temp_dir, 'SCHEMA_SEQUENCE')
                with open(schema_version_path, 'w') as f:
                    f.write(str(schema_version or ' '))
                tar.add(schema_version_path,
                        arcname=os.path.join(archive_name, 'SCHEMA_SEQUENCE'))
            zstd.stdin.close()
            zstd.wait()
        return archive_path

    def test_schema_mismatch_exception_for_dump_incorrect_schema(self):
        """ Tests that SchemaMismatchException is raised when the schema of the dump is old """
        with TemporaryDirectory() as temp_dir:
            # create a temp archive with incorrect SCHEMA_VERSION_CORE
            archive_name = 'temp_dump'
            archive_path = os.path.join(temp_dir, archive_name + '.tar.zst')
            archive_path = self.create_test_dump(
                temp_dir=temp_dir,
                archive_name=archive_name,
                archive_path=archive_path,
                schema_version=LISTENS_DUMP_SCHEMA_VERSION - 1
            )
            with self.assertRaises(SchemaMismatchException):
                self.ls.import_listens_dump(archive_path)

    def test_schema_mismatch_exception_for_dump_no_schema(self):
        """ Tests that SchemaMismatchException is raised when there is no schema version in the archive """
        with TemporaryDirectory() as temp_dir:
            archive_name = 'temp_dump'
            archive_path = os.path.join(temp_dir, archive_name + '.tar.zst')
            archive_path = self.create_test_dump(
                temp_dir=temp_dir,
                archive_name=archive_name,
                archive_path=archive_path
            )
            with self.assertRaises(SchemaMismatchException):
                self.ls.import_listens_dump(archive_path)
