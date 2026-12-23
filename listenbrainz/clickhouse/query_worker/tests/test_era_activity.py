from uuid import UUID

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.tests import (
    ActivityTestCase
)
from listenbrainz.db import couchdb


OLD, NEW, UNDATED, ANCIENT, OTHER_OLD = (UUID(int=i + 1) for i in range(5))
OLD_RELEASE, NEW_RELEASE, UNDATED_RELEASE, ANCIENT_RELEASE, OTHER_OLD_RELEASE, UNCACHED_RELEASE = (
    UUID(int=i + 101) for i in range(6))


@freeze_time("2024-02-01 12:00")
class EraActivityTestCase(ActivityTestCase):
    query_name = "clickhouse.era_activity"

    def set_years(self, groups):
        """Cache each release group with its year and one release."""
        self.client.command("TRUNCATE TABLE release_group_metadata_cache")
        self.client.command("TRUNCATE TABLE release_metadata_cache")
        self.client.insert("release_group_metadata_cache", [(group, "Title", year) for group, _, year in groups],
                           column_names=["release_group_mbid", "title", "first_release_date_year"])
        self.client.insert("release_metadata_cache", [(release, group) for group, release, _ in groups],
                           column_names=["release_mbid", "release_group_mbid"])

    def listen(self, user_id, release, count, day="2024-01-15"):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, release_name, release_mbid)
            SELECT {user_id:UInt32}, toDateTime({day:String}) + number, 'Artist', 'Album', {release:Nullable(UUID)}
              FROM numbers({count:UInt32})
        """, parameters={"user_id": user_id, "release": release, "count": count, "day": day})

    def era(self, user_id, range_="all_time"):
        doc = couchdb.fetch_clickhouse_stats(f"clickhouse_era_activity_{range_}_", user_id)
        return None if doc is None else doc["data"]

    def test_listens_by_release_group_year(self):
        self.set_years([(OLD, OLD_RELEASE, 1971), (OTHER_OLD, OTHER_OLD_RELEASE, 1971), (NEW, NEW_RELEASE, 2020),
                        (UNDATED, UNDATED_RELEASE, None), (ANCIENT, ANCIENT_RELEASE, 1799)])
        self.listen(1, NEW_RELEASE, 2)
        self.listen(1, OLD_RELEASE, 1)
        self.listen(1, OTHER_OLD_RELEASE, 3)
        self.listen(1, UNDATED_RELEASE, 5)
        self.listen(1, ANCIENT_RELEASE, 5)
        self.listen(1, UNCACHED_RELEASE, 5)
        self.listen(1, None, 5)
        self.listen(1, NEW_RELEASE, 7, day="2023-12-15")
        self.listen(2, UNDATED_RELEASE, 1)
        messages = self.refresh(["month", "all_time"])
        self.assertEqual([m["type"] for m in messages], ["clk_era_activity_start", "clk_era_activity",
                                                         "clk_era_activity_end"] * 2)
        self.assertEqual(self.era(1, "month"), [{"year": 1971, "listen_count": 4}, {"year": 2020, "listen_count": 2}])
        self.assertEqual(self.era(1), [{"year": 1971, "listen_count": 4}, {"year": 2020, "listen_count": 9}])
        # As in Spark, a user without a listen of a known year has no era activity.
        self.assertIsNone(self.era(2))

    def test_incremental_refresh_clears_activity_without_years(self):
        self.set_years([(OLD, OLD_RELEASE, 1971)])
        self.listen(1, OLD_RELEASE, 1)
        self.listen(1, None, 1)
        self.refresh(["all_time"])
        self.assertEqual(self.era(1), [{"year": 1971, "listen_count": 1}])
        self.delete_listens("user_id = 1 AND isNotNull(release_mbid)")
        batch, = self.refresh(["all_time"], incremental=True)
        self.assertEqual(batch["data"], [{"user_id": 1, "removed": True}])
        self.assertIsNone(self.era(1))

    def test_all_time_rereads_the_years_each_day(self):
        self.set_years([(OLD, OLD_RELEASE, 1980)])
        self.listen(1, OLD_RELEASE, 1)
        self.refresh(["all_time"])
        self.assertEqual(self.era(1), [{"year": 1980, "listen_count": 1}])
        # An earlier release moves the release group's first release year.
        self.client.command("ALTER TABLE release_group_metadata_cache UPDATE first_release_date_year = 1971 "
                            "WHERE true", settings={"mutations_sync": 2})
        self.assertEqual(self.refresh(["all_time"], incremental=True), [])
        with freeze_time("2024-02-02 12:00"):
            messages = self.refresh(["all_time"], incremental=True)
        self.assertEqual(messages[0]["type"], "clk_era_activity_start")
        self.assertEqual(self.era(1), [{"year": 1971, "listen_count": 1}])
