import json
import os

import sqlalchemy

import listenbrainz.db.donation as db_donation
import listenbrainz.db.user as db_user
import listenbrainz.db.user_setting as db_setting

from listenbrainz.db.testing import ADMIN_SQL_DIR, DatabaseTestCase


class UserSettingTestCase(DatabaseTestCase):
    def setUp(self):
        DatabaseTestCase.setUp(self)
        self.user = db_user.get_or_create(self.db_conn, 1, "user_setting_user")

    def test_set_timezone(self):
        # test if timezone is not null
        test_zonename = 'America/New_York'
        db_setting.set_timezone(self.db_conn, self.user['id'], test_zonename)
        result = db_setting.get(self.db_conn, self.user['id'])
        self.assertEqual(result['timezone_name'], test_zonename)

        # test if timezone is null
        test_zonename = None
        db_setting.set_timezone(self.db_conn, self.user['id'], test_zonename)
        result = db_setting.get(self.db_conn, self.user['id'])
        self.assertEqual(result['timezone_name'], 'UTC')

    def test_update_and_get_flair(self):
        self.assertIsNone(db_setting.get_flair(self.db_conn, self.user["id"]))

        # Setting only display_preference initializes flair to None
        db_setting.update_flair(self.db_conn, self.user["id"], None, "disabled")
        self.assertEqual(
            db_setting.get_flair(self.db_conn, self.user["id"]),
            {"flair": None, "display_preference": "disabled"},
        )
        self.assertEqual(db_setting.get_all_flairs(self.db_conn), [])

        # Setting only flair preserves existing display_preference
        db_setting.update_flair(self.db_conn, self.user["id"], "wave")
        self.assertEqual(
            db_setting.get_flair(self.db_conn, self.user["id"]),
            {"flair": "wave", "display_preference": "disabled"},
        )
        all_flairs = db_setting.get_all_flairs(self.db_conn)
        self.assertEqual(len(all_flairs), 1)
        self.assertEqual(all_flairs[0].musicbrainz_id, self.user["musicbrainz_id"])
        self.assertEqual(all_flairs[0].flair, "wave")

        # Updating only display_preference preserves flair
        db_setting.update_flair(self.db_conn, self.user["id"], None, "no_animations")
        self.assertEqual(
            db_setting.get_flair(self.db_conn, self.user["id"]),
            {"flair": "wave", "display_preference": "no_animations"},
        )

        # Passing empty string clears flair while keeping display_preference
        db_setting.update_flair(self.db_conn, self.user["id"], "")
        self.assertEqual(
            db_setting.get_flair(self.db_conn, self.user["id"]),
            {"flair": None, "display_preference": "no_animations"},
        )
        self.assertEqual(db_setting.get_all_flairs(self.db_conn), [])

    def test_flair_migration_and_donors_query(self):
        user_legacy_str = self.user
        user_legacy_null = db_user.get_or_create(self.db_conn, 2, "legacy_null_user")
        user_sql_null = db_user.get_or_create(self.db_conn, 3, "sql_null_user")
        user_existing_obj = db_user.get_or_create(self.db_conn, 4, "existing_obj_user")

        self.db_conn.execute(sqlalchemy.text("""
            INSERT INTO user_setting (user_id, timezone_name, flair)
            VALUES (:u1, NULL, CAST(:f1 AS jsonb)),
                   (:u2, NULL, CAST(:f2 AS jsonb)),
                   (:u3, 'UTC', NULL),
                   (:u4, NULL, CAST(:f4 AS jsonb))
        """), {
            "u1": user_legacy_str["id"],
            "f1": json.dumps("wave"),
            "u2": user_legacy_null["id"],
            "f2": json.dumps(None),
            "u3": user_sql_null["id"],
            "u4": user_existing_obj["id"],
            "f4": json.dumps({"flair": "shake", "display_preference": "no_animations"}),
        })
        self.db_conn.commit()

        migration_path = os.path.join(
            ADMIN_SQL_DIR,
            "updates",
            "2026-12-08-convert-user-setting-flair-to-json-object.sql",
        )
        with open(migration_path) as sql_file, self.db_conn.connection.cursor() as cursor:
            cursor.execute(sql_file.read())

        self.assertEqual(
            db_setting.get_flair(self.db_conn, user_legacy_str["id"]),
            {"flair": "wave", "display_preference": "all"},
        )
        self.assertEqual(
            db_setting.get_flair(self.db_conn, user_legacy_null["id"]),
            {"flair": None, "display_preference": "all"},
        )
        self.assertIsNone(db_setting.get_flair(self.db_conn, user_sql_null["id"]))
        self.assertEqual(
            db_setting.get_flair(self.db_conn, user_existing_obj["id"]),
            {"flair": "shake", "display_preference": "no_animations"},
        )

        all_flairs = {row.musicbrainz_id: row.flair for row in db_setting.get_all_flairs(self.db_conn)}
        self.assertEqual(
            all_flairs,
            {
                "user_setting_user": "wave",
                "existing_obj_user": "shake",
            },
        )

        donors = [
            {"editor_id": user_legacy_str["musicbrainz_row_id"]},
            {"editor_id": user_legacy_null["musicbrainz_row_id"]},
            {"editor_id": user_sql_null["musicbrainz_row_id"]},
            {"editor_id": user_existing_obj["musicbrainz_row_id"]},
        ]
        donors_with_flair = db_donation.get_flairs_for_donors(self.db_conn, donors)
        self.assertEqual(
            {d["musicbrainz_id"]: d["flair"] for d in donors_with_flair},
            {
                "user_setting_user": "wave",
                "legacy_null_user": None,
                "sql_null_user": None,
                "existing_obj_user": "shake",
            },
        )
