import listenbrainz.db.user as db_user
import listenbrainz.db.user_setting as db_setting

from listenbrainz.db.testing import DatabaseTestCase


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
