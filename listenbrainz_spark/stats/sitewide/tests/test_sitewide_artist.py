import json
from listenbrainz_spark.stats.sitewide import entity
from listenbrainz_spark.stats.user.tests import StatsTestCase


class SitewideArtistTestCase(StatsTestCase):

    def test_get_artist(self):
        with open(self.path_to_data_file("sitewide_top_artists_all_time.json")) as f:
            expected = json.load(f)
        received = list(entity.get_entity_stats("artists", "all_time"))
        # Verify existing sitewide entity stats and artist map outputs match expected
        sitewide_stats = [m for m in received if not m.get("type", "").startswith("excessive_listens")]
        self.assertCountEqual(expected, sitewide_stats)

        # Verify excessive listens lifecycle messages are generated
        excessive_start = [m for m in received if m.get("type") == "excessive_listens_start"]
        excessive_end = [m for m in received if m.get("type") == "excessive_listens_end"]
        self.assertEqual(len(excessive_start), 1)
        self.assertEqual(excessive_start[0]["total_records"], 0)
        self.assertEqual(excessive_start[0]["entity_type"], "artists")
        self.assertEqual(excessive_start[0]["stats_range"], "all_time")
        self.assertEqual(len(excessive_end), 1)
        self.assertEqual(excessive_end[0]["total_records"], 0)
