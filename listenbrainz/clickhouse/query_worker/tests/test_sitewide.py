import json
from unittest.mock import patch
from uuid import UUID

import pyarrow.parquet as pq
from freezegun import freeze_time

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import sitewide_messages
from listenbrainz.clickhouse.query_worker.artist_map import ensure_country_cache
from listenbrainz.clickhouse.query_worker.listens.import_state import STATS_EPOCH, set_import_state
from listenbrainz.clickhouse.query_worker.metadata_tables import ARTIST_COUNTRY_CACHE
from listenbrainz.clickhouse.query_worker.query_map import functions
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase, TEST_DATA_PATH
from listenbrainz.clickhouse.result_consumer.handlers import get_handler
from listenbrainz.db.stats import get_sitewide_stats, insert_sitewide_stats


ARTIST, GUEST, TRACK, EDITION, REISSUE, GROUP = (str(UUID(int=i + 1)) for i in range(6))


def clickhouse_report(stat, stats_range):
    return get_sitewide_stats(f"clickhouse_{stat}", stats_range)


@freeze_time("2024-02-01 12:00")
class SitewideTestCase(ActivityTestCase):
    mb_artists = [(1, ARTIST, "Singer"), (2, GUEST, "Guest")]

    def refresh(self, ranges, stats=None):
        self.store_listens()
        messages = list(functions["clickhouse.sitewide_stats"](ranges, stats))
        for message in messages:
            get_handler(message["type"])(message)
        return messages

    def test_spark_artist_and_map_fixtures(self):
        ensure_country_cache(self.client)
        artists = pq.read_table(TEST_DATA_PATH / "artist_country_code.parquet")
        self.client.insert_arrow(ARTIST_COUNTRY_CACHE.name, artists)
        self.set_artist_cache([(i, row["artist_mbid"], row["artist_name"])
                               for i, row in enumerate(artists.to_pylist(), 1)])
        self.load_spark_listens()
        self.refresh(["all_time"], ["artists", "artist_map"])
        expected = json.loads((TEST_DATA_PATH / "sitewide_top_artists_all_time.json").read_text())
        self.assertEqual(clickhouse_report("artists", "all_time")["count"], expected[0]["count"])
        for stat, fixture in zip(("artists", "artist_map"), expected, strict=True):
            self.assertEqual(clickhouse_report(stat, "all_time")["data"], fixture["data"])

    def test_artist_cap_combines_fallback_and_musicbrainz_ids_per_listener(self):
        ensure_country_cache(self.client)
        self.client.insert(ARTIST_COUNTRY_CACHE.name, [(ARTIST, "Singer", "GBR")])
        self.client.command("TRUNCATE TABLE artist_metadata_cache")
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            SELECT 1, toDateTime('2024-01-01') + number, if(number < 200, 'SINGER', 'Singer feat. Guest'), ['{ARTIST}']
              FROM numbers(400)
        """)
        self.store_listens()
        self.set_artist_cache(self.mb_artists)
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids)
            SELECT if(number < 400, 1, 2), toDateTime('2024-01-02') + number, 'Singer', ['{ARTIST}']
              FROM numbers(410)
        """)
        artists, artist_map = self.refresh(["month"], ["artists", "artist_map"])
        self.assertEqual(self.client.command("SELECT uniqExact(artist_id) FROM user_artist_stats_daily_live"), 3)
        expected = [{"artist_mbid": ARTIST, "artist_name": "Singer", "listen_count": 510}]
        self.assertEqual(artists["count"], 1)
        self.assertEqual(artists["data"], expected)
        self.assertEqual(artist_map["data"], [
            {"country": "GBR", "artist_count": 1, "listen_count": 510, "artists": expected}])

    def test_sitewide_stats_reads_existing_counts_without_running_maintenance(self):
        self.client.command("INSERT INTO listens (user_id, listened_at, artist_name) VALUES (1, '2024-01-01', 'A')")
        self.store_listens()
        self.delete_listens("user_id = 1")

        before, = functions["clickhouse.sitewide_stats"](["month"], ["artists"])
        self.assertEqual(before["count"], 1)
        functions["clickhouse.maintain_live_stats"]()
        after, = functions["clickhouse.sitewide_stats"](["month"], ["artists"])
        self.assertEqual(after["count"], 0)

    def test_publication_survives_ingestion_counter_reset_and_late_delivery(self):
        set_import_state(self.client, STATS_EPOCH, 1000)
        first, = self.refresh(["month"], ["artists"])
        set_import_state(self.client, STATS_EPOCH, 0)
        self.client.command("INSERT INTO listens (user_id, listened_at, artist_name) VALUES (1, '2024-01-01', 'A')")
        second, = self.refresh(["month"], ["artists"])
        get_handler(first["type"])(first)
        doc = clickhouse_report("artists", "month")
        self.assertEqual(doc["stats_epoch"], second["epoch"])
        self.assertEqual(doc["count"], 1)

    def test_range_boundaries_and_empty_reports(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name) VALUES
            (1, '2024-01-31 23:59:59', 'January'), (1, '2024-02-01', 'February'), (2, '2024-02-02', 'Future')
        """)
        messages = self.refresh(None)
        self.assertCountEqual([(m["stats_range"], m["stat"]) for m in messages],
                              [(r, s) for r in ALLOWED_STATISTICS_RANGE for s in sitewide_messages.STATS])
        self.assertEqual(clickhouse_report("artists", "month")["data"][0]["artist_name"], "January")
        self.assertEqual(clickhouse_report("artists", "this_month")["data"][0]["artist_name"], "February")
        self.assertEqual(clickhouse_report("artists", "all_time")["count"], 2)
        self.assertEqual(clickhouse_report("artists", "all_time")["to_ts"], 1706832000)
        for stat in sitewide_messages.STATS:
            doc = clickhouse_report(stat, "year")
            if stat == "listening_activity":
                self.assertEqual([b["listen_count"] for b in doc["data"]], [0] * 24)
            else:
                self.assertEqual(doc["data"], [])
            if stat in sitewide_messages.ENTITIES:
                self.assertEqual(doc["count"], 0)

    def test_preserves_spark_document_and_clears_deleted_listens_despite_late_delivery(self):
        insert_sitewide_stats("artists", "month", 0, 1, {"data": [], "count": 99})
        original = get_sitewide_stats("artists", "month")
        self.client.command("INSERT INTO listens (user_id, listened_at, artist_name) VALUES (1, '2024-01-01', 'A')")
        first, = self.refresh(["month", "month"], ["artists"])
        self.assertEqual(clickhouse_report("artists", "month")["count"], 1)
        self.delete_listens("user_id = 1")
        second, = self.refresh(["month"], ["artists"])
        get_handler(first["type"])(first)
        doc = clickhouse_report("artists", "month")
        self.assertEqual(get_sitewide_stats("artists", "month"), original)
        self.assertEqual(doc["stats_epoch"], second["epoch"])
        self.assertEqual(doc["data"], [])
        self.assertEqual(doc["count"], 0)

    def test_ranking_limits_after_combining_users_and_map_ranks_only_mbids(self):
        ensure_country_cache(self.client)
        self.client.insert(ARTIST_COUNTRY_CACHE.name, [(ARTIST, "Singer", "GBR")])
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, recording_name, release_name)
            SELECT 1, toDateTime('2024-01-01') + number, toString(intDiv(number, 2)), 'Song', 'Album'
              FROM numbers(2002)
        """)
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids, recording_name, release_name)
            VALUES (1, '2024-01-02', 'Submitted', ['{ARTIST}'], 'Song', 'Album'),
                   (2, '2024-01-02', '0', [], 'Song', 'Album')
        """)
        self.refresh(["month"], [*sitewide_messages.ENTITIES, "artist_map"])
        # Artist 0 is outside the first user's top 1,000, but the second user's play puts it first.
        for stat in sitewide_messages.ENTITIES:
            doc = clickhouse_report(stat, "month")
            self.assertEqual(doc["count"], 1002)
            self.assertEqual(len(doc["data"]), 1000)
            self.assertEqual(doc["data"][0]["artist_name"], "0")
            self.assertEqual(doc["data"][0]["listen_count"], 3)
            self.assertNotIn("1", [row["artist_name"] for row in doc["data"]])
        artist_map = clickhouse_report("artist_map", "month")
        self.assertEqual(artist_map["data"][0]["artists"], [
            {"artist_name": "Singer", "artist_mbid": ARTIST, "listen_count": 1}])

    @patch("listenbrainz.clickhouse.query_worker.sitewide_entities.ENTITY_LIMIT", 1)
    def test_empty_artist_names_are_rejected_only_after_ranking(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, artist_name, recording_name) VALUES
            (1, '2024-01-01', '', 'Top'), (1, '2024-01-02', '', 'Top'),
            (1, '2024-01-03', 'Artist', 'Other'), (1, '2024-01-04', '', 'Unranked')
        """)
        artists, recordings = self.refresh(["month"], ["artists", "recordings"])
        # Neither ranking backfills the rejected row. The unranked recording still counts.
        self.assertEqual((artists["count"], artists["data"]), (1, []))
        self.assertEqual((recordings["count"], recordings["data"]), (2, []))

    def test_unmatched_releases_and_missing_titles(self):
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, recording_name, release_name, release_mbid) VALUES
            (1, '2024-01-01', 'Artist', 'One', 'Album', NULL), (2, '2024-01-01', 'artist', 'Two', 'album', NULL),
            (2, '2024-01-01', 'Artist', 'One', 'Album', '{EDITION}'), (1, '2024-01-02', 'Artist', 'One', '', NULL),
            (2, '2024-01-03', 'Artist', 'One', NULL, NULL), (1, '2024-01-04', '', 'Ignored', NULL, NULL)
        """)
        self.refresh(["month"], ["recordings", "releases", "release_groups"])
        releases = clickhouse_report("releases", "month")
        self.assertEqual(releases["count"], 2)
        self.assertEqual(releases["data"][0], {"release_name": "Album", "release_mbid": None,
                         "artist_name": "Artist", "artist_mbids": [], "caa_id": None, "caa_release_mbid": None,
                         "listen_count": 2})
        self.assertEqual(releases["data"][1]["release_mbid"], EDITION)
        self.assertEqual(clickhouse_report("release_groups", "month")["count"], 1)
        recordings = clickhouse_report("recordings", "month")
        self.assertEqual(recordings["count"], 4)
        self.assertIsNone(recordings["data"][0]["release_name"])
        self.assertEqual(recordings["data"][0]["listen_count"], 2)

    def test_evolution_ranks_the_top_twenty_across_users_and_time_units(self):
        credits = [(UUID(int=100 + i), [UUID(int=200 + i)],
                    [{"artist_credit_name": f"Artist {i:02}", "artist_mbid": str(UUID(int=200 + i)),
                      "join_phrase": ""}]) for i in range(21)]
        self.client.insert("recording_artist_cache", credits,
                           column_names=["recording_mbid", "artist_mbids", "artists"])
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, recording_mbid)
            SELECT 1, toDateTime('2023-01-01'), arrayElement({mbids:Array(UUID)}, number + 1)
              FROM numbers(21)
        """, parameters={"mbids": [str(track) for track, _, _ in credits]})
        # Artist 00 wins on total plays. Artist 01 loses the tie for the last spot on name.
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, recording_mbid)
            VALUES (2, '2024-01-01', '{credits[0][0]}'), (2, '2024-01-02', NULL)
        """)
        # Evolution alone aggregates across listeners without materializing the rankings input.
        creates = self.finished_queries("Create", "user_recording_stats_daily_live")
        message, = self.refresh(["all_time"], ["artist_evolution_activity"])
        self.assertEqual(self.finished_queries("Create", "user_recording_stats_daily_live"), creates)
        self.assertEqual(self.finished_queries("Select", "user_recording_stats_daily_live"), 1)
        self.assertEqual(len(message["data"]), 21)
        self.assertEqual(message["data"][0]["time_unit"], 2024)
        self.assertEqual(message["data"][0]["artist_name"], "Artist 00")
        self.assertEqual({row["artist_name"] for row in message["data"]},
                         {f"Artist {i:02}" for i in range(21) if i != 1})

    def test_map_era_and_listening_activity_skip_recording_counts(self):
        counts = "user_recording_stats_daily_live"
        creates = self.finished_queries("Create", counts)
        messages = self.refresh(["month"], ["era_activity", "listening_activity", "artist_map"])
        self.assertEqual([m["stat"] for m in messages], ["listening_activity", "artist_map", "era_activity"])
        self.assertEqual(self.finished_queries("Create", counts), creates)
        self.assertEqual(self.finished_queries("Select", counts), 0)

    def test_either_ranking_shares_one_recording_scan_with_evolution(self):
        counts = "user_recording_stats_daily_live"
        for ranking in ("recordings", "releases"):
            with self.subTest(ranking=ranking):
                creates = self.finished_queries("Create", counts)
                messages = self.refresh(["month"], ["artist_evolution_activity", ranking, ranking])
                self.assertEqual([m["stat"] for m in messages], [ranking, "artist_evolution_activity"])
                self.assertEqual(self.finished_queries("Create", counts), creates + 1)
                self.assertEqual(self.finished_queries("Select", counts), 0)

    def test_all_reports(self):
        ensure_country_cache(self.client)
        self.client.insert(ARTIST_COUNTRY_CACHE.name, [(ARTIST, "Singer", "GBR"), (GUEST, "Guest", "GBR")])
        self.client.insert("release_metadata_cache", [
            (EDITION, GROUP, "Edition", "Album Artist", [GUEST], 123, REISSUE),
            (REISSUE, GROUP, "Reissue", "Album Artist", [GUEST], 456, REISSUE),
        ], column_names=["release_mbid", "release_group_mbid", "release_name", "album_artist_name",
                         "artist_credit_mbids", "caa_id", "caa_release_mbid"])
        self.client.insert("release_group_metadata_cache", [(GROUP, "Album", "Group Artist", [ARTIST], 1980)],
                           column_names=["release_group_mbid", "title", "artist_credit_name", "artist_credit_mbids",
                                         "first_release_date_year"])
        self.client.insert("recording_artist_cache", [(TRACK, [ARTIST], [
            {"artist_credit_name": "Credited", "artist_mbid": ARTIST, "join_phrase": ""}])],
                           column_names=["recording_mbid", "artist_mbids", "artists"])
        self.client.command(f"""
            INSERT INTO listens (user_id, listened_at, artist_name, artist_credit_mbids,
                                 recording_mbid, recording_name, release_mbid, release_name)
            SELECT if(number < 510, 1, 2), toDateTime('2024-01-01') + intDiv(number, 300) * 86400 + number,
                   'Artist', ['{ARTIST}', '{GUEST}'], '{TRACK}', if(number % 2, 'Song', 'SONG'),
                   if(number = 519, '{REISSUE}', '{EDITION}'), 'Submitted'
              FROM numbers(520)
        """)
        messages = self.refresh(["month"])
        self.assertCountEqual([m["stat"] for m in messages], sitewide_messages.STATS)
        docs = {stat: clickhouse_report(stat, "month") for stat in sitewide_messages.STATS}
        self.assertEqual(docs["artists"]["to_ts"], 1706745600)
        self.assertEqual(docs["artists"]["count"], 2)
        artists = [{"artist_name": "Singer", "artist_mbid": ARTIST, "listen_count": 510},
                   {"artist_name": "Guest", "artist_mbid": GUEST, "listen_count": 510}]
        self.assertEqual(docs["artists"]["data"], artists)
        self.assertEqual(docs["artist_map"]["data"], [
            {"country": "GBR", "artist_count": 2, "listen_count": 1020, "artists": artists}])
        self.assertEqual(docs["release_groups"]["data"], [
            {"listen_count": 510, "release_group_mbid": GROUP, "release_group_name": "Album",
             "artist_name": "Group Artist", "artist_mbids": [ARTIST], "caa_id": None, "caa_release_mbid": None}])
        self.assertEqual(docs["releases"]["count"], 2)
        self.assertEqual(docs["releases"]["data"][0],
                         {"listen_count": 509, "release_name": "Edition", "release_mbid": EDITION,
                          "artist_name": "Album Artist", "artist_mbids": [GUEST], "caa_id": 123,
                          "caa_release_mbid": REISSUE})
        self.assertEqual(docs["recordings"]["count"], 2)
        self.assertEqual(docs["recordings"]["data"][0],
                         {"listen_count": 509, "track_name": "SONG", "recording_mbid": TRACK,
                          "artist_name": "Artist", "artist_mbids": [ARTIST, GUEST], "caa_id": 123,
                          "caa_release_mbid": REISSUE, "release_name": "Submitted", "release_mbid": EDITION})
        self.assertEqual(docs["era_activity"]["data"], [{"year": 1980, "listen_count": 520}])
        self.assertEqual(docs["artist_evolution_activity"]["data"], [
            {"time_unit": day, "artist_name": "Credited", "artist_mbid": ARTIST, "listen_count": n}
            for day, n in [(2, 220), (1, 300)]])
        activity = docs["listening_activity"]["data"]
        self.assertEqual(len(activity), 62)
        self.assertEqual(activity[0]["time_range"], "01 December 2023")
        self.assertEqual([b["listen_count"] for b in activity], [0] * 31 + [300, 220] + [0] * 29)
