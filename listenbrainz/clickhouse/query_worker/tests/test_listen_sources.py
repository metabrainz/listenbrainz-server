import unittest

from freezegun import freeze_time

from listenbrainz.clickhouse.query_worker.listen_sources import (
    MAX_SOURCES, normalize_source, summarize_sources,
)
from listenbrainz.clickhouse.ingestion import changes
from listenbrainz.clickhouse.query_worker.tests import ActivityTestCase
from listenbrainz.db import couchdb


class NormalizeSourceTestCase(unittest.TestCase):

    def test_normalize_source(self):
        for submitted, name in [
            ("spotify.com", "Spotify"),
            ("open.spotify.com", "Spotify"),
            ("https://open.spotify.com/track/5fEjp2F0Sqr9fMuLSaDqz0", "Spotify"),
            ("www.bandcamp.com", "Bandcamp"),
            ("artist.bandcamp.com", "Bandcamp"),
            ("music.youtube.com", "YouTube Music"),
            ("youtube.com", "YouTube"),
            ("m.youtube.com", "YouTube"),
            ("music.apple.com", "Apple Music"),
            ("SPOTIFY", "Spotify"),
            ("youtube music", "YouTube Music"),
            ("jamendo", "Jamendo Music"),
            ("listenbrainz web", "Added manually"),
            ("  foobar2000 ", "foobar2000"),
            ("Pano Scrobbler", "Pano Scrobbler"),
            ("", "Unknown"),
            ("   ", "Unknown"),
        ]:
            with self.subTest(submitted=submitted):
                self.assertEqual(normalize_source(submitted)[0], name)

    def test_unknown_domains_are_kept(self):
        # apple.com alone is not Apple Music, and a lookalike domain is not its service.
        self.assertEqual(normalize_source("apple.com"), ("apple.com", "apple.com"))
        self.assertEqual(normalize_source("notspotify.com"), ("notspotify.com", "notspotify.com"))

    def test_summarize_merges_spellings(self):
        self.assertEqual(summarize_sources([
            ("open.spotify.com", 3), ("spotify.com", 4), ("Navidrome", 2), ("navidrome", 5), ("", 1),
            ("listenbrainz web", 1),
        ]), [
            # Equal counts are ordered by name.
            {"source": "navidrome", "listen_count": 7},
            {"source": "Spotify", "listen_count": 7},
            {"source": "Added manually", "listen_count": 1},
            {"source": "Unknown", "listen_count": 1},
        ])

    def test_summarize_sums_the_smallest_sources_as_other(self):
        counts = [(f"client {i}", 100 - i) for i in range(MAX_SOURCES + 5)] + [("other", 1)]
        sources = summarize_sources(counts)
        self.assertEqual(len(sources), MAX_SOURCES)
        self.assertEqual(sources[0], {"source": "client 0", "listen_count": 100})
        self.assertEqual(sources[-2], {"source": f"client {MAX_SOURCES - 2}", "listen_count": 100 - MAX_SOURCES + 2})
        self.assertEqual(sources[-1]["source"], "Other")
        # Nothing is lost: the counts still add up to all listens.
        self.assertEqual(sum(s["listen_count"] for s in sources), sum(count for _, count in counts))

    def test_summarize_keeps_a_users_own_other_below_the_cap(self):
        self.assertEqual(summarize_sources([("Other", 2), ("Spotify", 3)]), [
            {"source": "Spotify", "listen_count": 3},
            {"source": "Other", "listen_count": 2},
        ])


class ListenSourcesTestCase(ActivityTestCase):
    query_name = "clickhouse.listen_sources"

    def test_sources_per_user_and_range(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, listen_source) VALUES
              (1, '2024-01-03 10:00:00', 'spotify.com'), (1, '2024-01-04 10:00:00', 'open.spotify.com'),
              (1, '2024-01-05 10:00:00', 'foobar2000'), (1, '2023-06-01 10:00:00', 'bandcamp.com'),
              (1, '2024-01-06 10:00:00', ''),
              (2, '2024-01-31 23:59:59', 'Navidrome'), (2, '2024-02-01 00:00:00', 'navidrome')
        """)
        with freeze_time("2024-02-12 10:00:00"):
            messages = self.refresh(["all_time", "month"])
        self.assertEqual([m["type"] for m in messages], [
            "clk_listen_sources_start", "clk_listen_sources", "clk_listen_sources_end",
        ] * 2)

        def fetch(stats_range, user_id):
            return couchdb.fetch_exact_data(self.database_for({"stats_range": stats_range}), str(user_id))

        self.assertEqual(fetch("all_time", 1)["data"], [
            {"source": "Spotify", "listen_count": 2},
            {"source": "Bandcamp", "listen_count": 1},
            {"source": "foobar2000", "listen_count": 1},
            {"source": "Unknown", "listen_count": 1},
        ])
        self.assertEqual(fetch("all_time", 2)["data"], [{"source": "Navidrome", "listen_count": 2}])
        # January only: the June listen and the February listen are outside the range.
        month = fetch("month", 1)
        self.assertEqual(sum(row["listen_count"] for row in month["data"]), 4)
        self.assertNotIn("Bandcamp", {row["source"] for row in month["data"]})
        self.assertEqual(fetch("month", 2)["data"], [{"source": "Navidrome", "listen_count": 1}])

    def test_deletions_and_incremental_refresh(self):
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, listen_source) VALUES
              (1, '2024-01-03 10:00:00', 'spotify.com'), (1, '2024-01-04 10:00:00', 'foobar2000'),
              (2, '2024-01-05 10:00:00', 'deezer.com')
        """)
        with freeze_time("2024-02-01"):
            self.refresh(["all_time"], incremental=True)
        self.delete_listens("listen_source = 'foobar2000' OR user_id = 2")
        self.client.command("INSERT INTO listens (user_id, listened_at, listen_source) "
                            "VALUES (1, '2024-01-10 10:00:00', 'tidal.com')")
        with freeze_time("2024-02-01 01:00"):
            batch, = self.refresh(["all_time"], incremental=True)
        self.assertTrue(batch["incremental"])
        self.assertEqual({row["user_id"] for row in batch["data"]}, {1, 2})
        database = self.database_for(batch)
        self.assertEqual(couchdb.fetch_exact_data(database, "1")["data"], [
            {"source": "Spotify", "listen_count": 1},
            {"source": "TIDAL", "listen_count": 1},
        ])
        # Deleting a user's last listen in the range clears their report.
        self.assertTrue(couchdb.fetch_exact_data(database, "2")["removed"])

    def test_existing_installation_gets_the_source_column(self):
        # An event store from before listen sources has no column. Opening it adds the column and
        # keeps the listens it holds, which count as Unknown until they are backfilled again.
        self.client.command(f"ALTER TABLE {changes.EVENTS} DROP COLUMN listen_source")
        self.client.command("""
            INSERT INTO listens (user_id, listened_at, recording_msid)
            SELECT 1, toDateTime('2024-01-01 00:00:00', 'UTC') + number, generateUUIDv4() FROM numbers(3)
        """)
        columns = ", ".join(c for c in changes.PAYLOAD_COLUMNS if c != "listen_source")
        self.client.command(f"INSERT INTO {changes.EVENTS} (deleted, {columns}) SELECT 0, {columns} FROM listens",
                            settings={"async_insert": 0})
        changes.create_change_tables(self.client)
        self.assertEqual(self.client.query(
            f"SELECT listen_source, count() FROM {changes.EVENTS} GROUP BY listen_source"
        ).result_rows, [("", 3)])
