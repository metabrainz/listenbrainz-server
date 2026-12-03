import io
import json
import os.path
import shutil
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timezone, timedelta
from unittest import mock

from sqlalchemy import text

import listenbrainz.db.user as db_user
from listenbrainz.background.listens_importer import import_listens
from listenbrainz.background.listens_importer.base import BaseListensImporter
from listenbrainz.background.listens_importer.storage import cleanup_import_files
from listenbrainz.background.migrate_imports import FILE_MISSING_PROGRESS, migrate_imports
from listenbrainz.garage import delete_objects, ensure_bucket, get_garage_client, \
    get_user_data_import_bucket, list_object_names
from listenbrainz.metadata_cache.spotify.handler import SpotifyCrawlerHandler

from listenbrainz.tests.integration import ListenAPIIntegrationTestCase
from listenbrainz.webserver import db_conn, listens_conn


# case: (service, sample file in testdata or the method that builds the sample zip, run_import date range)
# The listens and metadata each case must produce are in testdata/import_expected/<case>.json.
IMPORT_CASES = {
    "spotify": ("spotify", "create_spotify_zip", {"from_date": datetime(2015, 1, 1), "to_date": datetime(2024, 1, 1)}),
    "spotify_skipped_tracks": ("spotify", "create_spotify_skipped_tracks_zip",
                               {"from_date": datetime(2012, 1, 1), "to_date": datetime(2024, 1, 1)}),
    "listenbrainz": ("listenbrainz", "create_listenbrainz_export_zip", {}),
    "listenbrainz_mixed_validity": ("listenbrainz", "create_listenbrainz_mixed_validity_zip", {}),
    "listenbrainz_all_invalid": ("listenbrainz", "create_listenbrainz_all_invalid_zip", {}),
    "librefm": ("librefm", "librefm.csv", {}),
    "librefm_no_album_column": ("librefm", "librefm_no_album_column.csv", {}),
    "librefm_date_range": ("librefm", "librefm.csv", {"from_date": datetime(2023, 1, 1, tzinfo=timezone.utc),
                                                     "to_date": datetime(2023, 12, 1, tzinfo=timezone.utc)}),
    "librefm_no_header": ("librefm", "librefm_no_header.csv", {}),
    "librefm_with_comments": ("librefm", "librefm_with_comments.csv", {}),
    "librefm_via_maloja": ("librefm", "librefm_via_maloja.csv", {}),
    "panoscrobbler": ("panoscrobbler", "panoscrobbler.jsonl", {}),
    "maloja": ("maloja", "maloja.json", {}),
    "maloja_malformed": ("maloja", "maloja_malformed.json", {}),
    "audioscrobbler": ("audioscrobbler", ".scrobbler.log", {}),
    "spinitron": ("spinitron", "spinitron_sample.csv", {}),
}


class ImportTestCase(ListenAPIIntegrationTestCase):

    def setUp(self):
        super().setUp()
        self.user = db_user.get_or_create(self.db_conn, 1850, "listens-import")
        db_user.agree_to_gdpr(self.db_conn, self.user["musicbrainz_id"])

    def tearDown(self):
        with self.app.app_context():
            client, bucket = self.get_import_storage()
            for error in delete_objects(client, bucket, list_object_names(client, bucket)):
                self.fail(f"Failed to remove import file {error.get('Key')}: {error.get('Message')}")
        super().tearDown()

    def get_import_storage(self):
        """ Get the garage client and the bucket the uploaded import files are stored in. """
        client = get_garage_client()
        bucket = get_user_data_import_bucket()
        ensure_bucket(client, bucket)
        return client, bucket

    def put_import_file(self, object_name, contents=b"import file contents"):
        """ Put a file in the import bucket, as if the webserver had uploaded it. """
        with self.app.app_context():
            client, bucket = self.get_import_storage()
            client.put_object(Bucket=bucket, Key=object_name, Body=contents)

    def list_import_files(self):
        with self.app.app_context():
            client, bucket = self.get_import_storage()
            return list_object_names(client, bucket)

    def create_zip(self, name, items: list[tuple[str, str]]) -> io.BytesIO:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in items:
                zf.write(item[0], item[1])
        buffer.seek(0)
        buffer.name = name
        return buffer

    def insert_sample_spotify_data(self):
        with open(self.path_to_data_file("spotify_cache_album.json"), "r") as f:
            data = json.load(f)
        album = SpotifyCrawlerHandler.transform_album(data)
        now = datetime.now(tz=timezone.utc)
        expires = now + timedelta(days=365)

        from listenbrainz.metadata_cache.store import insert
        insert(self.listens_conn.connection.cursor(), "spotify_cache", album, now, expires)
        self.listens_conn.connection.commit()

    def create_empty_zip(self):
        return self.create_zip("empty.zip", [])

    def create_spotify_zip(self):
        return self.create_zip("spotify.zip", [
            (
                self.path_to_data_file("spotify_streaming_2023.json"),
                "Spotify Extended Streaming History/Streaming_History_Audio_2023.json"
            ),
            (
                self.path_to_data_file("spotify_streaming_endsong_0.json"),
                "MyData/endsong_0.json"
            )
        ])

    def create_spotify_skipped_tracks_zip(self):
        return self.create_zip("spotify.zip", [
            (
                self.path_to_data_file("spotify_skipped_tracks.json"),
                "Spotify Extended Streaming History/Streaming_History_Audio_2023.json"
            )
        ])

    def create_listenbrainz_export_zip(self):
        return self.create_zip("listenbrainz_export.zip", [
            (
                self.path_to_data_file("listenbrainz_listens.jsonl"),
                "listens/2025/8.jsonl"
            )
        ])

    def create_listenbrainz_mixed_validity_zip(self):
        return self.create_zip("listenbrainz_mixed_validity.zip", [
            (
                self.path_to_data_file("listenbrainz_mixed_validity.jsonl"),
                "listens/2025/8.jsonl"
            )
        ])

    def create_listenbrainz_all_invalid_zip(self):
        return self.create_zip("listenbrainz_all_invalid.zip", [
            (
                self.path_to_data_file("listenbrainz_all_invalid.jsonl"),
                "listens/2025/8.jsonl"
            )
        ])

    def test_api_invalid_auth(self):
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": self.create_empty_zip(),
            },
            content_type="multipart/form-data"
        )
        self.assert401(response)

        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": self.create_empty_zip(),
            },
            headers={"Authorization": "Token invalidtoken"},
            content_type="multipart/form-data"
        )
        self.assert401(response)

        old_reject_setting = self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"]
        try:
            self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"] = True
            response = self.client.post(
                self.custom_url_for("import_listens_api_v1.create_import_task"),
                data={
                    "service": "spotify",
                    "file": self.create_empty_zip(),
                },
                headers={"Authorization": f"Token {self.user['auth_token']}"},
                content_type="multipart/form-data"
            )
            self.assert401(response)
        finally:
            self.app.config["REJECT_LISTENS_WITHOUT_USER_EMAIL"] = old_reject_setting

        db_user.pause(self.db_conn, self.user["id"])
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": self.create_empty_zip(),
            },
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert401(response)

    def test_api_success(self):
        from_date = datetime(2024, 1, 1, tzinfo=timezone.utc)
        to_date = datetime.now(tz=timezone.utc)
        data = {
            "service": "spotify",
            "file": self.create_empty_zip(),
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
        }
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data=data,
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert200(response)
        # the test environment's worker may pick the import up as soon as it is created, so only the
        # response is checked here
        data = response.json
        self.assertEqual(data["service"], "spotify")
        self.assertEqual(data["metadata"]["status"], "waiting")
        self.assertEqual(data["metadata"]["filename"], "empty.zip")

    def test_get_list_and_delete_import(self):
        from_date = datetime(2024, 1, 1, tzinfo=timezone.utc)
        object_name = "empty.zip"
        self.put_import_file(object_name)
        import_id = self.create_import_row(object_name)

        response = self.client.get(
            self.custom_url_for("import_listens_api_v1.get_import_task", import_id=import_id),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
        )
        self.assert200(response)
        data = response.json
        self.assertEqual(data["metadata"]["status"], "waiting")
        self.assertEqual(data["metadata"]["filename"], "empty.zip")
        self.assertEqual(data["service"], "spotify")
        self.assertEqual(datetime.fromisoformat(data["from_date"]), from_date)

        response = self.client.get(
            self.custom_url_for("import_listens_api_v1.list_import_tasks"),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
        )
        self.assert200(response)
        data = response.json
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["import_id"], import_id)
        self.assertEqual(data[0]["service"], "spotify")
        self.assertEqual(data[0]["metadata"]["status"], "waiting")

        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.delete_import_task", import_id=import_id),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
        )
        self.assert200(response)
        self.assertEqual([], self.list_import_files())

        response = self.client.get(
            self.custom_url_for("import_listens_api_v1.list_import_tasks"),
            headers={"Authorization": f"Token {self.user['auth_token']}"},
        )
        self.assert200(response)
        self.assertEqual(len(response.json), 0)

    def test_api_existing_import(self):
        self.create_import_row("existing.zip", status="in_progress")
        data = {
            "service": "spotify",
            "file": self.create_empty_zip(),
        }
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data=data,
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "An import task is already in progress!")

    def test_api_invalid_service(self):
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={"file": self.create_empty_zip(), "service": "invalidservice"},
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "This service is not supported!")

        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={"file": self.create_empty_zip()},
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "No service selected!")

    def test_invalid_date(self):
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": self.create_empty_zip(),
                "from_date": "invaliddate"
            },
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid from_date format!")

        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": self.create_empty_zip(),
                "to_date": "invaliddate"
            },
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Invalid to_date format!")

    def test_invalid_service_file_combination(self):
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "spotify",
                "file": open(self.path_to_data_file("librefm.csv"), "rb"),
            },
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Only zip files are allowed for this service!")

        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data={
                "service": "librefm",
                "file": self.create_empty_zip(),
            },
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert400(response)
        self.assertEqual(response.json["error"], "Only csv files are allowed for this service!")

    def test_file_path_attack(self):
        file = self.create_empty_zip()
        data = {
            "service": "spotify",
            "file": (file, "../etc/passwd.zip"),
        }
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data=data,
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert200(response)
        # the object name must not be able to escape the bucket's top level
        object_name = response.json["file_path"]
        self.assertNotIn("/", object_name)
        self.assertTrue(object_name.endswith("etc_passwd.zip"), object_name)

    def test_import_task_auth(self):
        from_date = datetime(2024, 1, 1, tzinfo=timezone.utc)
        to_date = datetime.now(tz=timezone.utc)
        data = {
            "service": "spotify",
            "file": self.create_empty_zip(),
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
        }
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data=data,
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert200(response)

        import_id = response.json["import_id"]
        url = self.custom_url_for("import_listens_api_v1.get_import_task", import_id=import_id)

        response = self.client.get(
            url,
            headers={"Authorization": f"Token {self.user2['auth_token']}"},
        )
        self.assert404(response)

        response = self.client.get(url)
        self.assert401(response)

        url = self.custom_url_for("import_listens_api_v1.delete_import_task", import_id=import_id)
        response = self.client.post(
            url,
            headers={"Authorization": f"Token {self.user2['auth_token']}"},
        )
        self.assert404(response)

        response = self.client.post(url)
        self.assert401(response)

    def test_import_librefm(self):
        """ The whole import pipeline: the upload, the background worker, the listens writer and the API. """
        data = {
            "service": "librefm",
            "file": open(self.path_to_data_file("librefm.csv"), "rb")
        }
        response = self.client.post(
            self.custom_url_for("import_listens_api_v1.create_import_task"),
            data=data,
            headers={"Authorization": f"Token {self.user['auth_token']}"},
            content_type="multipart/form-data"
        )
        self.assert200(response)
        import_id = response.json["import_id"]

        url = self.custom_url_for("api_v1.get_listens", user_name=self.user["musicbrainz_id"])
        response = self.wait_for_query_to_have_items(url, num_items=3, attempts=20)
        listens = response.json["payload"]["listens"]
        self.assertEqual([listen["listened_at"] for listen in listens], [1704067200, 1690348225, 1690347960])

        # the worker records the import's final counts after it has submitted the listens
        for _ in range(20):
            response = self.client.get(
                self.custom_url_for("import_listens_api_v1.get_import_task", import_id=import_id),
                headers={"Authorization": f"Token {self.user['auth_token']}"},
            )
            self.assert200(response)
            metadata = response.json["metadata"]
            if metadata["status"] in ("completed", "failed"):
                break
            time.sleep(0.5)
        self.assertEqual(metadata["status"], "completed")
        self.assertEqual(metadata["attempted_count"], 3)
        self.assertEqual(metadata["success_count"], 3)

    def test_imports_match_expected_output(self):
        """ Each sample export, imported in this process, submits exactly the listens in its expected output file. """
        self.insert_sample_spotify_data()
        for case, (service, sample, dates) in IMPORT_CASES.items():
            with self.subTest(case=case):
                file = getattr(self, sample)() if sample.startswith("create_") else open(self.path_to_data_file(sample), "rb")
                with file:
                    listens, metadata = self.run_import(service, file, **dates)
                with open(self.path_to_data_file(os.path.join("import_expected", f"{case}.json"))) as f:
                    expected = json.load(f)
                self.assertEqual({"metadata": metadata, "listens": listens}, expected)

    def test_unsupported_listens_importer_service(self):
        # can happen when the background_tasks container is not updated in production but the web container is
        self.db_conn.execute(text("ALTER TYPE user_data_import_service_type ADD VALUE IF NOT EXISTS 'foobar'"))
        self.db_conn.commit()
        import_id = self.create_import_row("xyz.zip", service="foobar")

        with self.app.app_context(), self.assertRaises(ValueError):
            import_listens(db_conn, listens_conn, self.user["id"], {"import_id": import_id})

        metadata = self.get_import_row(import_id).metadata
        self.assertEqual(metadata["status"], "failed")
        self.assertEqual(metadata["progress"], "Unsupported service: foobar")

    def create_import_row(self, file_path, status="waiting", service="spotify"):
        """ Insert a user data import row directly, as if the file had been uploaded to disk. """
        result = self.db_conn.execute(text("""
            INSERT INTO user_data_import (user_id, service, from_date, to_date, file_path, metadata)
                 VALUES (:user_id, :service, :from_date, :to_date, :file_path, :metadata)
              RETURNING id
        """), {
            "user_id": self.user["id"],
            "service": service,
            "from_date": datetime(2024, 1, 1, tzinfo=timezone.utc),
            "to_date": datetime.now(tz=timezone.utc),
            "file_path": file_path,
            "metadata": json.dumps({"status": status, "progress": "", "filename": os.path.basename(file_path)}),
        })
        self.db_conn.commit()
        return result.first().id

    def run_import(self, service, file, from_date=None, to_date=None):
        """ Run an import of file in this process, as the background worker would.

        The import has no background task, so the test environment's worker never picks it up.
        submit_listens is patched out, so this checks the listens the importer builds, not what is stored:
        test_import_librefm covers the rest of the pipeline.

        Args:
            service: the service the file was exported from
            file: an open binary file, named like the uploaded file
            from_date: the earliest listen to import, the API's default if None
            to_date: the latest listen to import, the API's default if None

        Returns:
            the listens the import submitted, newest first, and the import's final metadata
        """
        filename = os.path.basename(file.name)
        object_name = f"{uuid.uuid4()}-{filename}"
        self.put_import_file(object_name, file.read())
        result = self.db_conn.execute(text("""
            INSERT INTO user_data_import (user_id, service, from_date, to_date, file_path, metadata)
                 VALUES (:user_id, :service, :from_date, :to_date, :file_path, :metadata)
              RETURNING id
        """), {
            "user_id": self.user["id"],
            "service": service,
            "from_date": from_date or datetime.fromtimestamp(0, timezone.utc),
            "to_date": to_date or datetime.now(timezone.utc),
            "file_path": object_name,
            "metadata": json.dumps({"status": "waiting", "progress": "", "filename": filename}),
        })
        import_id = result.first().id
        self.db_conn.commit()

        submitted = []
        with self.app.app_context(), mock.patch.object(
            BaseListensImporter, "submit_listens", lambda _, listens, *args: submitted.extend(listens)
        ):
            import_listens(db_conn, listens_conn, self.user["id"], {"import_id": import_id})
        listens = sorted(submitted, key=lambda listen: listen["listened_at"], reverse=True)
        return listens, self.get_import_row(import_id).metadata

    def get_import_row(self, import_id):
        result = self.db_conn.execute(
            text("SELECT file_path, metadata FROM user_data_import WHERE id = :import_id"),
            {"import_id": import_id}
        )
        return result.first()

    def test_migrate_imports(self):
        upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, upload_dir, True)

        pending_name = "11111111-1111-1111-1111-111111111111-pending.zip"
        finished_name = "22222222-2222-2222-2222-222222222222-finished.zip"
        orphan_name = "33333333-3333-3333-3333-333333333333-orphan.zip"
        missing_name = "44444444-4444-4444-4444-444444444444-missing.zip"

        # the paths of imports created before the migration are absolute paths on disk
        pending_id = self.create_import_row(os.path.join(upload_dir, pending_name))
        finished_id = self.create_import_row(
            os.path.join(upload_dir, finished_name), status="completed", service="listenbrainz"
        )
        missing_id = self.create_import_row(os.path.join(upload_dir, missing_name), status="waiting", service="librefm")

        for name in (pending_name, finished_name, orphan_name):
            with open(os.path.join(upload_dir, name), "wb") as f:
                f.write(b"contents of " + name.encode())

        with self.app.app_context():
            client, bucket = self.get_import_storage()

            migrate_imports(db_conn, upload_dir, dry_run=True)
            self.assertEqual([], self.list_import_files())
            self.assertEqual("waiting", self.get_import_row(missing_id).metadata["status"])
            self.assertTrue(self.get_import_row(pending_id).file_path.startswith(upload_dir))

            migrate_imports(db_conn, upload_dir)

            # only the file of the import that has not run yet is uploaded
            self.assertEqual([pending_name], self.list_import_files())
            uploaded = client.get_object(Bucket=bucket, Key=pending_name)
            with uploaded["Body"] as body:
                self.assertEqual(b"contents of " + pending_name.encode(), body.read())

        # the on disk paths are rewritten to the object names
        self.assertEqual(pending_name, self.get_import_row(pending_id).file_path)
        self.assertEqual(finished_name, self.get_import_row(finished_id).file_path)

        # the import whose file is nowhere to be found cannot be run
        missing = self.get_import_row(missing_id)
        self.assertEqual("failed", missing.metadata["status"])
        self.assertEqual(FILE_MISSING_PROGRESS, missing.metadata["progress"])
        self.assertEqual("waiting", self.get_import_row(pending_id).metadata["status"])

        # source files are kept unless asked otherwise
        self.assertEqual({pending_name, finished_name, orphan_name}, set(os.listdir(upload_dir)))

        with self.app.app_context():
            # re-running does not upload again and removes the source files when asked to
            migrate_imports(db_conn, upload_dir, delete_source=True)
            self.assertEqual([pending_name], self.list_import_files())
        self.assertEqual([], os.listdir(upload_dir))

    def test_cleanup_import_files_removes_files_of_imports_that_will_not_run(self):
        """ An import that has run, been cancelled or failed leaves its uploaded file behind. """
        pending_name = "66666666-6666-6666-6666-666666666666-pending.zip"
        failed_name = "77777777-7777-7777-7777-777777777777-failed.zip"
        completed_name = "88888888-8888-8888-8888-888888888888-completed.zip"
        cancelled_name = "99999999-9999-9999-9999-999999999999-cancelled.zip"
        self.create_import_row(pending_name)
        self.create_import_row(failed_name, status="failed", service="listenbrainz")
        self.create_import_row(completed_name, status="completed", service="listenbrainz")
        self.create_import_row(cancelled_name, status="cancelled", service="listenbrainz")
        for name in (pending_name, failed_name, completed_name, cancelled_name):
            self.put_import_file(name)

        with self.app.app_context():
            # a file that was only just uploaded may belong to an import that is still being
            # created, it is left alone until it is old enough
            cleanup_import_files(db_conn)
            self.assertEqual(
                {pending_name, failed_name, completed_name, cancelled_name},
                set(self.list_import_files())
            )

            with mock.patch("listenbrainz.background.listens_importer.storage.IMPORT_FILE_MIN_AGE",
                            timedelta(minutes=-1)):
                cleanup_import_files(db_conn)
            self.assertEqual([pending_name], self.list_import_files())

    def test_migrate_imports_does_not_fail_imports_when_no_file_was_found(self):
        """ Pointing the migration at the wrong directory must not fail every pending import. """
        upload_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, upload_dir, True)

        missing_name = "55555555-5555-5555-5555-555555555555-missing.zip"
        missing_id = self.create_import_row(os.path.join(upload_dir, missing_name))

        with self.app.app_context():
            self.get_import_storage()

            migrate_imports(db_conn, upload_dir)
            self.assertEqual("waiting", self.get_import_row(missing_id).metadata["status"])

            # unless the operator confirms that this is expected
            migrate_imports(db_conn, upload_dir, mark_missing_failed=True)

        missing = self.get_import_row(missing_id)
        self.assertEqual("failed", missing.metadata["status"])
        self.assertEqual(FILE_MISSING_PROGRESS, missing.metadata["progress"])
