import signal
import time
from datetime import datetime, timezone
from itertools import permutations
from unittest.mock import patch

import requests_mock
from sqlalchemy import text

from data.model.external_service import ExternalServiceType
from listenbrainz.db import external_service_oauth, listens, listens_importer, user as db_user
from listenbrainz.listens_importer.lastfm import LastfmImporter
from listenbrainz.listenstore import DEFAULT_LISTENS_PER_FETCH
from listenbrainz.tests.integration import ListenAPIIntegrationTestCase
from listenbrainz.webserver import listenstore_connection


class LastfmTimestampTestCase(ListenAPIIntegrationTestCase):
    """LB-2056: distinguish a clock offset between clients from a second play."""

    start = 1700000000
    lastfm_client = "ListenBrainz lastfm importer v2"
    first_mbid = "1c4d126b-4038-41b4-844b-0b92480c4cd1"
    second_mbid = "0fee6446-7c68-4676-9e0c-aad45ea1b100"

    def setUp(self):
        super().setUp()
        self._save_account()

    def _save_account(self, username="lastfm_user", offset=None):
        external_service_oauth.save_token(
            self.db_conn, user_id=self.user["id"], service=ExternalServiceType.LASTFM,
            access_token=None, refresh_token=None, token_expires_ts=None,
            record_listens=True, scopes=[], external_user_id=username,
            latest_listened_at=datetime.fromtimestamp(self.start + offset, timezone.utc) if offset is not None else None,
        )

    def _wait_for_listen(self, title, offset, client, count=1, *, min_rows=1):
        limit = max(DEFAULT_LISTENS_PER_FETCH, min_rows)
        for _ in range(50):
            rows = [
                (listen.data["track_name"], listen.ts_since_epoch - self.start,
                 listen.data["additional_info"]["submission_client"])
                for listen in listenstore_connection.store.fetch_listens(self.user, limit=limit)
            ]
            if len(rows) >= min_rows and rows.count((title, offset, client)) >= count:
                return rows
            time.sleep(0.1)
        self.fail(f"Timed out waiting for {(title, offset, client)} in PostgreSQL. Found {rows}")

    def _submit_navidrome(self, title, offset, duration, *, recording_mbid=None, release_mbid=None):
        info = {"submission_client": "navidrome"}
        if recording_mbid:
            info["recording_mbid"] = recording_mbid
        if release_mbid:
            info["release_mbid"] = release_mbid
        if duration is not None:
            info["duration_ms"] = round(duration * 1000)
        response = self.send_data({
            "listen_type": "single",
            "payload": [{
                "listened_at": self.start + offset,
                "track_metadata": {
                    "artist_name": "Test Artist", "track_name": title, "release_name": "Test Album",
                    "additional_info": info,
                },
            }],
        })
        self.assert200(response)
        self._wait_for_listen(title, offset, "navidrome")

    def _lastfm_tracks(self, plays):
        """Each play supplies a title, timestamp offset and optional recording, release and artist MBIDs."""
        return [
            {
                "artist": {"#text": "Test Artist", "mbid": mbid[2] if len(mbid) > 2 else ""}, "name": title,
                "album": {"#text": "Test Album", "mbid": mbid[1] if len(mbid) > 1 else ""},
                "mbid": mbid[0] if mbid else "",
                "date": {"uts": str(self.start + offset)},
            }
            for title, offset, *mbid in reversed(plays)
        ]

    def _import_lastfm(self, *pages, importer=None):
        """Accept pages in playback order. Last.fm numbers the newest page first."""
        with self.app.app_context(), requests_mock.Mocker() as mock:
            # Even an empty history needs an initial response for the page count.
            for page, plays in enumerate(reversed(pages or ([],)), start=1):
                mock.get(f"{self.app.config['LASTFM_API_URL']}?page={page}", json={
                    "recenttracks": {"@attr": {"totalPages": str(len(pages))}, "track": self._lastfm_tracks(plays)},
                })
            self.assertEqual((importer or LastfmImporter()).process_all_users(), (1, 0))
        return listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)

    def _check_import(self, navidrome, lastfm, expected_imports, duration=210, *, split=None):
        """Each play is a (title, seconds from start) pair, in playback order."""
        for title, offset in navidrome:
            self._submit_navidrome(title, offset, duration)

        # Bound the matching interval and wait for an unrelated row in the same writer batch.
        before, after = ("Before", -600), ("After", 1500)
        pages = [[before, *lastfm, after]] if split is None else [[before, *lastfm[:split]], [*lastfm[split:], after]]
        status = self._import_lastfm(*pages)
        rows = self._wait_for_listen(*after, self.lastfm_client)
        expected = [(title, offset, "navidrome") for title, offset in navidrome]
        expected.extend((title, offset, self.lastfm_client) for title, offset in [before, *expected_imports, after])
        self.assertCountEqual(rows, expected)
        self.assertEqual(status["status"]["count"], len(expected_imports) + 2)
        self.assertEqual(status["latest_listened_at"], self.start + after[1])

    def test_lastfm_90_seconds_later(self):
        self._check_import(
            navidrome=[("A", 0), ("B", 210)],
            lastfm=[("A", 90), ("B", 300)],
            expected_imports=[],
        )

    def test_lastfm_two_minutes_earlier(self):
        self._check_import(
            navidrome=[("A", 0), ("B", 300)],
            lastfm=[("A", -120), ("B", 180)],
            expected_imports=[], duration=300,
        )

    def test_fractional_duration_matches_whole_second_timestamps(self):
        self._check_import([("A", 0), ("B", 210)], [("A", 90), ("B", 300)], [], duration=209.65)

    def test_fractional_duration_does_not_extend_replay_window(self):
        plays = [("A", 105), ("B", 315)]
        self._check_import([("A", 0), ("B", 210)], plays, plays, duration=209.999)

    def test_full_second_gap_breaks_the_sequence(self):
        plays = [("A", 90), ("B", 300)]
        self._check_import([("A", 0), ("B", 210)], plays, plays, duration=209)

    def test_earlier_pair_at_end_of_sync(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        first = self._import_lastfm([("A", -120), ("B", 180)])
        self.assertEqual(first["latest_listened_at"], self.start + 180)
        self.assertEqual(first["status"]["count"], 0)

        self._import_lastfm([("After", 1500)])
        rows = self._wait_for_listen("After", 1500, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 300, "navidrome"), ("After", 1500, self.lastfm_client),
        ])

    def _check_separate_syncs(self, offset, ends):
        plays = [("A", 0), ("B", 210), ("C", 420)]
        start = 0
        for end in ends:
            batch = plays[start:end]
            for title, ts in batch:
                self._submit_navidrome(title, ts, 210)
            status = self._import_lastfm([(title, ts + offset) for title, ts in batch])
            self.assertEqual(status["latest_listened_at"], self.start + batch[-1][1] + offset)
            self.assertEqual(status["status"], {"state": "Synced", "count": 0})
            self._import_lastfm([])
            start = end

        status = self._import_lastfm([("C", 720)])
        rows = self._wait_for_listen("C", 720, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("C", 420, "navidrome"), ("C", 720, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 1)

    def test_separate_syncs_later_scrobbles(self):
        self._check_separate_syncs(90, [1, 2, 3])

    def test_separate_syncs_earlier_scrobbles(self):
        self._check_separate_syncs(-90, [1, 2, 3])

    def test_separate_syncs_extend_later_pair(self):
        self._check_separate_syncs(90, [2, 3])

    def test_separate_syncs_extend_earlier_pair(self):
        self._check_separate_syncs(-90, [2, 3])

    def _check_offset_change(self, direction):
        for title, ts in [("A", 0), ("B", 210), ("C", 420)]:
            self._submit_navidrome(title, ts, 210)
        # A has its own offset. Only B and C can confirm one another.
        self._import_lastfm([("A", direction * 20), ("B", 210 + direction * 90)])
        status = self._import_lastfm([("C", 420 + direction * 90), ("C", 720)])
        rows = self._wait_for_listen("C", 720, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("C", 420, "navidrome"),
            ("A", direction * 20, self.lastfm_client), ("C", 720, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)
        self.assertEqual(status["latest_listened_at"], self.start + 720)

    def test_offset_change_before_later_pair(self):
        self._check_offset_change(1)

    def test_offset_change_before_earlier_pair(self):
        self._check_offset_change(-1)

    def test_offset_change_keeps_repeated_track(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("A", 210, 210)
        self._submit_navidrome("B", 420, 210)
        self._import_lastfm([("A", 20), ("A", 300)])
        status = self._import_lastfm([("B", 510), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [("A", 20), ("A", 300), ("B", 510), ("After", 900)])
        self.assertEqual(status["status"]["count"], 4)

    def test_repeat_before_pair_in_one_batch(self):
        plays = [("A", 20), ("A", 300), ("B", 510)]
        self._check_import([("A", 0), ("A", 210), ("B", 420)], plays, plays)

    def test_repeat_before_pair_across_pages(self):
        plays = [("A", 20), ("A", 300), ("B", 510)]
        self._check_import([("A", 0), ("A", 210), ("B", 420)], plays, plays, split=2)

    def _check_repeat_chain(self, titles, shift, keep_chain, retry=False):
        # The overlap starts inside a repeat. Whether the first play matched
        # determines whether the next one can start a pair, all the way down the chain.
        plays = []
        for i, title in enumerate(titles):
            self._submit_navidrome(title, i * 360, 360)
            plays.append((title, i * 360 + shift))
        replay = (titles[-1], len(titles) * 360 + shift)
        if retry:
            status = self._retry_after_page_failure(plays[:7], plays[7:] + [replay], saved_offset=plays[3][1])
        else:
            status = self._import_lastfm(plays[:6], plays[6:] + [replay])
        rows = self._wait_for_listen(*replay, self.lastfm_client)
        expected = plays + [replay] if keep_chain else [replay]
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client], expected)
        self.assertEqual(status["status"]["count"], len(expected))
        self.assertEqual(status["latest_listened_at"], self.start + replay[1])

    def test_unmatched_repeat_chain_across_pages(self):
        self._check_repeat_chain("AABBCCDDE", 90, keep_chain=True)

    def test_confirmed_repeat_chain_across_pages(self):
        self._check_repeat_chain("ABBCCDDEF", -90, keep_chain=False)

    def test_unmatched_repeat_chain_on_retry(self):
        self._check_repeat_chain("AABBCCDDE", -90, keep_chain=True, retry=True)

    def test_confirmed_repeat_chain_on_retry(self):
        self._check_repeat_chain("ABBCCDDEF", 90, keep_chain=False, retry=True)

    def test_repeat_before_pair_after_pending_play(self):
        for title, ts in [("A", 0), ("A", 210), ("B", 420)]:
            self._submit_navidrome(title, ts, 210)
        self._import_lastfm([("A", 20)])
        status = self._import_lastfm([("A", 300), ("B", 510), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [("A", 20), ("A", 300), ("B", 510), ("After", 900)])
        self.assertEqual(status["status"]["count"], 4)

    def test_repeat_before_pair_after_confirmed_match(self):
        # The first A is already accounted for by X. The second A can pair with B.
        self._check_import(
            [("X", -210), ("A", 0), ("A", 210), ("B", 420)],
            [("X", -190), ("A", 20), ("A", 300), ("B", 510)], [],
        )

    def _check_confirmed_repeat_after_rejection(self, separate_sync):
        for title, ts in [("X", -210), ("A", 0), ("A", 210), ("B", 420)]:
            self._submit_navidrome(title, ts, 210)
        first = [("X", -190), ("A", 20)]
        if separate_sync:
            self._import_lastfm(first)
            first = []
        status = self._import_lastfm([*first, ("", 120)])
        self.assertEqual(status["latest_listened_at"], self.start + 120)
        status = self._import_lastfm([("A", 300), ("B", 510), ("B", 720)])
        rows = self._wait_for_listen("B", 720, self.lastfm_client)
        self.assertEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client], [("B", 720)])
        self.assertEqual(status["status"]["count"], 1)

    def test_confirmed_repeat_after_rejected_tail(self):
        self._check_confirmed_repeat_after_rejection(separate_sync=False)

    def test_confirmed_repeat_after_rejected_sync(self):
        self._check_confirmed_repeat_after_rejection(separate_sync=True)

    def test_rejected_tail_prevents_extending_confirmed_pair(self):
        for title, ts in [("X", -210), ("A", 0), ("B", 210)]:
            self._submit_navidrome(title, ts, 210)
        self._import_lastfm([("X", -190), ("A", 20), ("", 120)])
        status = self._import_lastfm([("B", 230), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertIn(("B", 230, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 2)

    def test_repeat_before_pair_continues_across_syncs(self):
        for title, ts in [("A", 0), ("A", 210), ("A", 420), ("B", 630)]:
            self._submit_navidrome(title, ts, 210)
        first = [("A", 20), ("A", 300)]
        second = [("A", 510), ("B", 720), ("After", 1000)]
        self._import_lastfm(first)
        status = self._import_lastfm(second)
        rows = self._wait_for_listen("After", 1000, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client], first + second)
        self.assertEqual(status["status"]["count"], 5)

    def _check_pair_after_interruption(self, gap=0, interruption=()):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210 + gap, 210)
        self._submit_navidrome("C", 420 + gap, 210)
        # Only B and C are consecutive. C arrives in the next sync, followed by a replay.
        self._import_lastfm([("A", 90), *interruption, ("B", 300 + gap)])
        status = self._import_lastfm([("C", 510 + gap), ("C", 720 + gap)])
        rows = self._wait_for_listen("C", 720 + gap, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210 + gap, "navidrome"), ("C", 420 + gap, "navidrome"),
            ("A", 90, self.lastfm_client), ("C", 720 + gap, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)
        self.assertEqual(status["latest_listened_at"], self.start + 720 + gap)

    def test_pair_after_interruption_by_rejected_title(self):
        self._check_pair_after_interruption(interruption=[("", 180)])

    def test_pair_after_interruption_by_one_second_gap(self):
        self._check_pair_after_interruption(gap=1)

    def test_pair_after_interruption_by_longer_gap(self):
        self._check_pair_after_interruption(gap=30)

    def test_pair_after_ambiguous_navidrome_plays(self):
        self._check_import(
            [("A", 0), ("A", 180), ("B", 390), ("C", 600)],
            [("A", 90), ("B", 480), ("C", 690), ("C", 900)],
            [("A", 90), ("C", 900)],
        )

    def test_pair_after_ambiguous_scrobbles(self):
        self._check_import(
            [("A", 0), ("B", 210), ("C", 420)],
            [("A", -90), ("A", 90), ("B", 300), ("C", 510), ("C", 720)],
            [("A", -90), ("A", 90), ("C", 720)],
        )

    def _check_pair_after_ambiguous_plays(self, offset):
        for title, ts in [("A", 0), ("A", 180), ("B", 390), ("C", 600)]:
            self._submit_navidrome(title, ts, 210)
        self._import_lastfm([("A", 90), ("B", 390 + offset)])
        status = self._import_lastfm([("C", 600 + offset), ("C", 900)])
        rows = self._wait_for_listen("C", 900, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [("A", 90), ("C", 900)])
        self.assertEqual(status["status"]["count"], 2)

    def test_later_pair_across_syncs_after_ambiguous_plays(self):
        self._check_pair_after_ambiguous_plays(90)

    def test_earlier_pair_across_syncs_after_ambiguous_plays(self):
        self._check_pair_after_ambiguous_plays(-90)

    def _start_live_pair(self, navidrome, scrobbles, offset):
        for ts in navidrome:
            self._submit_navidrome("A", ts, 210)
        self._submit_navidrome("B", 390, 210)
        first = self._import_lastfm([*scrobbles, ("B", 390 + offset)])
        self.assertEqual(first["latest_listened_at"], self.start + 390 + offset)
        self.assertEqual(first["status"]["count"], len(scrobbles))

    def _check_live_pair(self, navidrome, scrobbles, offset):
        self._start_live_pair(navidrome, scrobbles, offset)
        # C has not been played yet when the first sync finishes.
        self._submit_navidrome("C", 600, 210)
        self._import_lastfm([("C", 600 + offset)])
        status = self._import_lastfm([("C", 900)])
        rows = self._wait_for_listen("C", 900, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [*scrobbles, ("C", 900)])
        self.assertEqual(status["status"]["count"], len(scrobbles) + 1)

    def test_live_pair_after_ambiguous_navidrome_plays(self):
        self._check_live_pair([0, 180], [("A", 90)], 90)

    def test_earlier_live_pair_after_ambiguous_navidrome_plays(self):
        self._check_live_pair([0, 180], [("A", 90)], -90)

    def test_live_pair_after_ambiguous_scrobbles(self):
        self._check_live_pair([180], [("A", 90), ("A", 270)], 90)

    def test_earlier_live_pair_after_ambiguous_scrobbles(self):
        self._check_live_pair([180], [("A", 90), ("A", 270)], -90)

    def _check_interrupted_competing_pair(self, navidrome, scrobbles):
        for title, ts, duration in navidrome:
            self._submit_navidrome(title, ts, duration)
        self._submit_navidrome("C", 420, 210)
        self._import_lastfm([*scrobbles, ("C", 510)])

        # Neither play of B is safe to discard. Only C and D confirm each other across syncs.
        self._submit_navidrome("D", 630, 210)
        status = self._import_lastfm([("D", 720), ("D", 930)])
        rows = self._wait_for_listen("D", 930, self.lastfm_client)
        expected = [(title, ts) for title, ts in scrobbles if title] + [("D", 930)]
        self.assertCountEqual([(title, ts) for title, ts, client in rows if client == self.lastfm_client], expected)
        self.assertEqual(status["status"]["count"], len(expected))
        self.assertEqual(status["latest_listened_at"], self.start + 930)

    def test_gap_breaks_earlier_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("A", 0, 209), ("B", 210, 210)], [("A", -90), ("B", 120), ("B", 300)],
        )

    def test_gap_breaks_later_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("A", 0, 210), ("B", 210, 209)], [("A", -90), ("B", 120), ("B", 300)],
        )

    def test_rejected_title_breaks_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("A", 0, 210), ("B", 210, 210)], [("A", -90), ("", 15), ("B", 120), ("B", 300)],
        )

    def test_tied_timestamp_breaks_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("A", 0, 210), ("B", 210, 210)], [("A", -90), ("B", 120), ("Other", 120), ("B", 300)],
        )

    def test_repeated_track_cannot_form_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("B", 0, 210), ("B", 210, 210)], [("B", -90), ("B", 120), ("B", 300)],
        )

    def test_unmatched_repeat_cannot_start_competing_pair(self):
        self._check_interrupted_competing_pair(
            [("A", -210, 210), ("A", 0, 210), ("B", 210, 210)],
            [("A", -190), ("A", -90), ("B", 120), ("B", 300)],
        )

    def test_interruption_after_pending_play_becomes_ambiguous(self):
        self._submit_navidrome("B", 210, 210)
        self._import_lastfm([("B", 120)])
        self._submit_navidrome("B", 30, 210)
        self._submit_navidrome("C", 420, 210)
        self._import_lastfm([("", 225), ("C", 330)])
        self._submit_navidrome("D", 630, 210)
        status = self._import_lastfm([("D", 540), ("D", 930)])
        rows = self._wait_for_listen("D", 930, self.lastfm_client)
        self.assertCountEqual([(title, ts) for title, ts, client in rows if client == self.lastfm_client],
                              [("B", 120), ("D", 930)])
        self.assertEqual(status["status"]["count"], 2)

    def test_live_pair_keeps_repeated_track_after_ambiguous_plays(self):
        self._start_live_pair([0, 180], [("A", 90)], 90)
        # The two B plays have the same offset but cannot confirm one another.
        self._submit_navidrome("B", 600, 210)
        status = self._import_lastfm([("B", 690)])
        rows = self._wait_for_listen("B", 690, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [("A", 90), ("B", 480), ("B", 690)])
        self.assertEqual(status["status"]["count"], 3)

    def test_live_pair_releases_unconfirmed_play_once(self):
        self._start_live_pair([0, 180], [("A", 90)], 90)
        with patch("listenbrainz.listens_importer.lastfm.time", return_value=time.time() + 480):
            self._import_lastfm()
            status = self._import_lastfm()
        rows = self._wait_for_listen("B", 480, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [("A", 90), ("B", 480)])
        self.assertEqual(status["status"]["count"], 2)

    def test_separate_syncs_longer_second_track(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", 90)])
        # Half of B's duration extends half a second past the Last.fm cursor.
        self._submit_navidrome("B", 210, 241)
        status = self._import_lastfm([("B", 300), ("B", 541)])
        rows = self._wait_for_listen("B", 541, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("B", 210, "navidrome"), ("B", 541, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_separate_syncs_longer_track_after_confirmed_pair(self):
        self._submit_navidrome("A", 0, 120)
        self._submit_navidrome("B", 120, 120)
        self._import_lastfm([("A", 50), ("B", 170)])
        self._submit_navidrome("C", 240, 300)
        status = self._import_lastfm([("C", 290)])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start + 290)

    def _check_restart_after_gap(self, start):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        self._import_lastfm([("A", 90), ("B", 300)])
        self._import_lastfm([])
        self._submit_navidrome("C", start, 210)
        self._import_lastfm([("C", start + 90)])
        self._submit_navidrome("D", start + 210, 210)
        status = self._import_lastfm([("D", start + 300)])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start + start + 300)

    def test_separate_syncs_restart_after_gap(self):
        self._check_restart_after_gap(1800)

    def test_separate_syncs_restart_before_timeout(self):
        self._check_restart_after_gap(570)

    def test_separate_syncs_unrelated_leading_play(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("Other", -600), ("A", 90)])
        self._wait_for_listen("Other", -600, self.lastfm_client)
        self._submit_navidrome("B", 210, 210)
        status = self._import_lastfm([("B", 300), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("Other", -600, self.lastfm_client), ("A", 0, "navidrome"), ("B", 210, "navidrome"),
            ("After", 900, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_separate_syncs_keep_competing_plays_of_longer_track(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", 90)])
        self._submit_navidrome("B", 210, 300)
        status = self._import_lastfm([("B", 120), ("B", 300)])
        rows = self._wait_for_listen("B", 300, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("A", 90, self.lastfm_client),
            ("B", 120, self.lastfm_client), ("B", 300, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 3)

    def test_separate_syncs_keep_competing_play_before_checkpoint(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("B", 70), ("A", 90)])
        self._wait_for_listen("B", 70, self.lastfm_client)
        # B's window reaches both sides of the checkpoint, including the earlier B.
        self._submit_navidrome("B", 210, 300)
        status = self._import_lastfm([("B", 300)])
        rows = self._wait_for_listen("B", 300, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("B", 70, self.lastfm_client),
            ("A", 90, self.lastfm_client), ("B", 300, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 3)

    def test_separate_syncs_preserve_repeated_track(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", 90)])
        self._submit_navidrome("A", 210, 210)
        status = self._import_lastfm([("A", 300)])
        rows = self._wait_for_listen("A", 300, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("A", 210, "navidrome"), ("A", 90, self.lastfm_client), ("A", 300, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_separate_syncs_keep_conflicting_recording(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", 90)])
        self._submit_navidrome("B", 210, 210, recording_mbid=self.first_mbid)
        status = self._import_lastfm([("B", 300, self.second_mbid)])
        rows = self._wait_for_listen("B", 300, self.lastfm_client)
        self.assertIn(("A", 90, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 2)

    def test_separate_syncs_keep_competing_replay(self):
        self._submit_navidrome("A", 0, 300)
        self._import_lastfm([("A", -120)])
        self._submit_navidrome("B", 210, 300)
        # Both Last.fm plays of A could match the same Navidrome submission.
        status = self._import_lastfm([("B", 90), ("A", 120)])
        rows = self._wait_for_listen("A", 120, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("A", -120, self.lastfm_client),
            ("B", 90, self.lastfm_client), ("A", 120, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 3)

    def test_separate_syncs_keep_newly_ambiguous_submission(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", -90)])
        self._submit_navidrome("A", -180, 210)
        self._submit_navidrome("B", 210, 210)
        status = self._import_lastfm([("B", 120)])
        rows = self._wait_for_listen("B", 120, self.lastfm_client)
        self.assertIn(("A", -90, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 2)

    def test_separate_syncs_release_isolated_play_once(self):
        self._submit_navidrome("A", 0, 210)
        first = self._import_lastfm([("A", 90)])
        self.assertEqual(first["status"], {"state": "Synced", "count": 0})
        with patch("listenbrainz.listens_importer.lastfm.time", return_value=time.time() + 480):
            released = self._import_lastfm()
            self.assertEqual(released["status"]["count"], 1)
            status = self._import_lastfm()
        rows = self._wait_for_listen("A", 90, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 90, self.lastfm_client)])
        self.assertEqual(status["latest_listened_at"], self.start + 90)
        self.assertEqual(status["status"], {"state": "Synced", "count": 1})

    def _resave_pending_play(self, username="lastfm_user", offset=100):
        self._submit_navidrome("A", 0, 300)
        first = self._import_lastfm([("A", 100)])
        self.assertEqual(first["status"]["count"], 0)
        self.assertEqual(first["latest_listened_at"], self.start + 100)
        self._save_account(username, offset)

    def test_resave_preserves_pending_play_before_replay(self):
        self._resave_pending_play()
        status = self._import_lastfm([("A", 400)])
        rows = self._wait_for_listen("A", 400, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 100, self.lastfm_client), ("A", 400, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 2)

    def test_resave_preserves_pending_play_until_timeout(self):
        self._resave_pending_play()
        with patch("listenbrainz.listens_importer.lastfm.time", return_value=time.time() + 500):
            self.assertEqual(self._import_lastfm()["status"]["count"], 1)
            self.assertEqual(self._import_lastfm()["status"]["count"], 1)
        self._wait_for_listen("A", 100, self.lastfm_client)

    def test_resave_hides_checkpoint_only_status(self):
        self._resave_pending_play()
        response = self.client.get(self.custom_url_for("api_v1.latest_import", user_name=self.user["musicbrainz_id"]))
        self.assert200(response)
        self.assertEqual(response.json["latest_import"], self.start + 100)
        self.assertIsNone(response.json["status"])

    def _check_pending_play_reset(self):
        status = self._import_lastfm([("Other", 400)])
        rows = self._wait_for_listen("Other", 400, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("Other", 400, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_account_change_discards_pending_play(self):
        self._resave_pending_play(username="different_user")
        self._check_pending_play_reset()

    def test_cursor_change_discards_pending_play(self):
        self._resave_pending_play(offset=200)
        self._check_pending_play_reset()

    def test_account_switch_during_fetch_cannot_restore_old_pending_play(self):
        self.temporary_login(self.user["login_id"])
        db_user.update_user_details(self.db_conn, self.user["id"], self.user["musicbrainz_id"], "verified@example.com")
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        url = self.custom_url_for("settings.music_services_connect", service_name="lastfm")
        timestamp = datetime.fromtimestamp(self.start + 90, timezone.utc).isoformat(timespec="milliseconds")
        new_history = [("B", 300), ("B", 510)]

        def switch_account(request, context):
            # The settings POST validates the new Last.fm account before saving it.
            with self.app.app_context():
                self.assert200(self.client.post(url, json={
                    "external_user_id": "new_lastfm_user", "latest_listened_at": timestamp.replace("+00:00", "Z"),
                }))
            return {"recenttracks": {"track": self._lastfm_tracks([("A", 90)])}}

        with self.app.app_context(), requests_mock.Mocker() as mock:
            api = self.app.config["LASTFM_API_URL"]
            mock.get(f"{api}?user=new_lastfm_user", json={
                "recenttracks": {"@attr": {"totalPages": "2", "total": "2"}, "track": self._lastfm_tracks(new_history)[:1]},
            })
            mock.get(f"{api}?user=lastfm_user", [
                {"json": {"recenttracks": {"@attr": {"totalPages": "1"}}}},
                {"json": switch_account},
            ])
            self.assertEqual(LastfmImporter().process_all_users(), (1, 0))

        # A from the old account would falsely confirm B from the new account.
        status = self._import_lastfm(new_history)
        rows = self._wait_for_listen("B", 510, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 210, "navidrome"), ("B", 300, self.lastfm_client), ("B", 510, self.lastfm_client),
        ])
        self.assertEqual(status["status"], {"state": "Synced", "count": 2})
        self.assertEqual(status["latest_listened_at"], self.start + 510)
        self.assertEqual(self._import_lastfm(), status)

    def test_cursor_change_before_publication_discards_stale_batch(self):
        with self.app.app_context():
            importer = LastfmImporter()
            match = importer.filter_existing_listens

            def advance_cursor(*args, **kwargs):
                batch = match(*args, **kwargs)
                listens_importer.update_latest_listened_at(
                    self.db_conn, self.user["id"], ExternalServiceType.LASTFM, self.start + 600,
                )
                return batch

            with patch.object(importer, "filter_existing_listens", side_effect=advance_cursor), \
                    patch.object(importer, "submit_listens_to_listenbrainz") as submit:
                status = self._import_lastfm([("A", 90)], importer=importer)
            submit.assert_not_called()
            self.assertEqual(status["latest_listened_at"], self.start + 600)

    def _change_during_fetch(self, change, importer=None):
        def response(request, context):
            change()
            return {"recenttracks": {"track": self._lastfm_tracks([("A", 90)])}}

        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], [
                {"json": {"recenttracks": {"@attr": {"totalPages": "1"}}}},
                {"json": response},
            ])
            importer = importer or LastfmImporter()
            with patch.object(importer, "submit_listens_to_listenbrainz") as submit:
                self.assertEqual(importer.process_all_users(), (1, 0))
            submit.assert_not_called()

    def test_disconnect_during_fetch_cannot_recreate_import(self):
        def disconnect():
            external_service_oauth.delete_token(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, True)

        self._change_during_fetch(disconnect)
        status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
        self.assertIsNone(status["status"])

    def test_account_switch_during_idle_poll_discards_expired_play(self):
        self._submit_navidrome("A", 0, 210)
        self._import_lastfm([("A", 90)])

        def switch_account(request, context):
            self._save_account("another_user", 90)
            return {"recenttracks": {"@attr": {"totalPages": "0"}}}

        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], json=switch_account)
            importer = LastfmImporter()
            with patch("listenbrainz.listens_importer.lastfm.time", return_value=time.time() + 500), \
                    patch.object(importer, "submit_listens_to_listenbrainz") as submit:
                self.assertEqual(importer.process_all_users(), (1, 0))
            submit.assert_not_called()
            status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
            self.assertIsNone(status["status"])

    def test_reconnected_account_does_not_inherit_old_fetch_error(self):
        def reconnect(request, context):
            external_service_oauth.delete_token(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, True)
            self._save_account()
            context.status_code = 404
            return {}

        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], json=reconnect)
            importer = LastfmImporter()
            with patch.object(importer, "notify_new_error") as notify:
                importer.process_all_users()
            status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
            self.assertIsNone(status["error"])
            self.assertIsNone(status["status"])
            notify.assert_not_called()

    def test_reclaimed_worker_cannot_publish_or_release_new_claim(self):
        service = ExternalServiceType.LASTFM

        def reclaim():
            listens_importer.release_user_claims(self.db_conn, [self.user["id"]], service)
            self.assertEqual(len(listens_importer.claim_users_to_process(self.db_conn, service)), 1)

        self._change_during_fetch(reclaim)
        self.assertEqual(listens_importer.claim_users_to_process(self.db_conn, service), [])

    def test_shutdown_during_fetch_still_releases_claim_immediately(self):
        with self.app.app_context():
            importer = LastfmImporter()

            def shutdown():
                importer._release_on_shutdown(signal.SIGTERM, None)
                claims = listens_importer.claim_users_to_process(self.db_conn, ExternalServiceType.LASTFM)
                self.assertEqual([claim["user_id"] for claim in claims], [self.user["id"]])

            self._change_during_fetch(shutdown, importer)
        self.assertEqual(listens_importer.claim_users_to_process(self.db_conn, ExternalServiceType.LASTFM), [])

    def test_shutdown_during_publish_cannot_restore_old_account_checkpoint(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        with self.app.app_context():
            importer = LastfmImporter()
            publish = importer.submit_listens_to_listenbrainz
            switched = False

            def shutdown(*args, **kwargs):
                nonlocal switched
                publish(*args, **kwargs)
                importer._release_on_shutdown(signal.SIGTERM, None)
                # Try the settings save on a separate connection without blocking the publisher.
                switched = self.db_conn.execute(text("""
                    SELECT id FROM external_service_oauth
                     WHERE user_id = :user_id AND service = 'lastfm'
                       FOR UPDATE SKIP LOCKED
                """), {"user_id": self.user["id"]}).scalar() is not None
                if switched:
                    self._save_account("new_lastfm_user", 90)

            with patch.object(importer, "submit_listens_to_listenbrainz", side_effect=shutdown) as submit:
                self._import_lastfm([("Before", -600), ("A", 90)], importer=importer)
            submit.assert_called_once()

        if not switched:
            self._save_account("new_lastfm_user", 90)
        status = self._import_lastfm([("B", 300), ("B", 510)])
        rows = self._wait_for_listen("B", 510, self.lastfm_client)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertEqual(status["status"], {"state": "Synced", "count": 2})
        self.assertEqual(self._import_lastfm(), status)

    def test_shutdown_during_publish_keeps_claim_until_page_is_saved(self):
        with self.app.app_context():
            importer = LastfmImporter()
            publish = importer.submit_listens_to_listenbrainz
            competing_worker = []

            def shutdown(*args, **kwargs):
                publish(*args, **kwargs)
                importer._release_on_shutdown(signal.SIGTERM, None)
                with self.app.app_context():
                    competing_worker.append(LastfmImporter().process_all_users())

            with patch.object(importer, "submit_listens_to_listenbrainz", side_effect=shutdown):
                status = self._import_lastfm([("Before", 0), ("A", 600)], [("A", 810)], importer=importer)

        self.assertEqual(competing_worker, [(0, 0)])
        self.assertEqual(status["latest_listened_at"], self.start)
        self.assertEqual(status["status"]["count"], 1)
        resumed = self._import_lastfm([("A", 600), ("A", 810)])
        self.assertEqual(resumed["status"], {"state": "Synced", "count": 3})
        rows = self._wait_for_listen("A", 810, self.lastfm_client)
        self.assertIn(("A", 600, self.lastfm_client), rows)
        self.assertEqual(self._import_lastfm(), resumed)

    def _pending_then_exact(self, recording_mbid):
        self._submit_navidrome("A", 0, 210, recording_mbid=self.first_mbid)
        status = self._import_lastfm([("A", 90, self.first_mbid)])
        self.assertEqual(status["status"]["count"], 0)
        self._submit_navidrome("A", 90, 210, recording_mbid=recording_mbid)

    def test_matching_pending_exact_before_replay(self):
        self._pending_then_exact(self.first_mbid)
        status = self._import_lastfm([("A", 300, self.first_mbid)])
        rows = self._wait_for_listen("A", 300, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("A", 90, "navidrome"), ("A", 300, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 1)

    def test_matching_pending_exact_on_idle(self):
        self._pending_then_exact(self.first_mbid)
        with patch("listenbrainz.listens_importer.lastfm.time", return_value=time.time() + 480):
            status = self._import_lastfm()
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start + 90)

    def test_matching_pending_conflicting_id(self):
        self._pending_then_exact(self.second_mbid)
        status = self._import_lastfm([("A", 300, self.first_mbid)])
        rows = self._wait_for_listen("A", 300, self.lastfm_client)
        self.assertIn(("A", 90, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 2)

    def _check_long_window(self, ends):
        # C's window reaches back to 49.5s. A at 50s cannot compete for C.
        self._submit_navidrome("A", 0, 120)
        self._submit_navidrome("B", 120, 120)
        self._submit_navidrome("C", 240, 381)
        plays = [("A", 50), ("B", 170), ("C", 290)]
        start = 0
        for end in ends:
            self._import_lastfm(plays[start:end])
            start = end
        status = self._import_lastfm([("C", 671)])
        rows = self._wait_for_listen("C", 671, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 120, "navidrome"), ("C", 240, "navidrome"),
            ("C", 671, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 1)

    def test_matching_long_window_after_pending_play(self):
        self._check_long_window([1, 3])

    def test_matching_long_window_after_confirmed_pair(self):
        self._check_long_window([2, 3])

    def test_matching_long_window_across_three_syncs(self):
        self._check_long_window([1, 2, 3])

    def test_matching_after_unrelated_full_page(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        earlier = [("Other", -120 - i * 210) for i in reversed(range(200))]
        self._import_lastfm(earlier[:1], earlier[1:] + [("A", 90)])
        status = self._import_lastfm([("B", 300), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertNotIn(("A", 90, self.lastfm_client), rows)
        self.assertNotIn(("B", 300, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 201)

    def test_matching_after_unrelated_confirmed_pair(self):
        for title, offset in [("A", 0), ("B", 210), ("C", 1800), ("D", 2010)]:
            self._submit_navidrome(title, offset, 210)
        self._import_lastfm([("A", 90), ("B", 300), ("Other", 1680), ("C", 1890)])
        status = self._import_lastfm([("D", 2100), ("After", 2700)])
        rows = self._wait_for_listen("After", 2700, self.lastfm_client)
        self.assertCountEqual([(title, ts) for title, ts, client in rows if client == self.lastfm_client],
                              [("Other", 1680), ("After", 2700)])
        self.assertEqual(status["status"]["count"], 2)

    def test_skip_all_exact_copies_and_keep_replay(self):
        self._check_import(
            navidrome=[("A", 0)], lastfm=[("A", 0), ("A", 0), ("A", 210)],
            expected_imports=[("A", 210)],
        )

    def _submit_partial_matches(self, release_mbid=None):
        # Different durations give the two submissions distinct MSIDs at the same second.
        self._submit_navidrome("A", 0, 210, recording_mbid=self.first_mbid)
        self._submit_navidrome("A", 0, 220, release_mbid=release_mbid)
        self._wait_for_listen("A", 0, "navidrome", count=2)

    def test_partial_matches_prefer_recording_id_and_keep_replay(self):
        self._submit_partial_matches()
        status = self._import_lastfm([("A", 0, self.first_mbid.upper()), ("A", 0, self.second_mbid), ("A", 220)])
        rows = self._wait_for_listen("A", 220, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 0, "navidrome"), ("A", 220, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_partial_matches_reversed_across_pages(self):
        self._submit_partial_matches()
        status = self._import_lastfm([("A", 0, self.second_mbid)], [("A", 0, self.first_mbid)])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start)

    def _mixed_mbid_plays(self):
        self._submit_partial_matches(release_mbid=self.second_mbid)
        # Only the recording-only submission can match the other release.
        other_release = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        return ("A", 0, self.first_mbid, self.second_mbid), ("A", 0, self.first_mbid, other_release)

    def test_mixed_mbids_keep_later_replay(self):
        first, second = self._mixed_mbid_plays()
        status = self._import_lastfm([first, second, ("A", 220, self.first_mbid, self.second_mbid)])
        rows = self._wait_for_listen("A", 220, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 0, "navidrome"), ("A", 220, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_mixed_mbids_reversed_across_pages(self):
        first, second = self._mixed_mbid_plays()
        status = self._import_lastfm([second], [first])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start)

    def test_mixed_mbids_keep_conflicting_release(self):
        first, second = self._mixed_mbid_plays()
        third_release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        status = self._import_lastfm([first], [second, ("A", 0, self.first_mbid, third_release)])
        self.assertEqual(status["status"]["count"], 1)
        self._assert_imported_release(third_release)

    def _equal_candidates(self):
        self._submit_partial_matches()
        # Both fit either submission, but only one has a matching recording MBID.
        other_release = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        return ("A", 0, "", self.second_mbid), ("A", 0, self.first_mbid, other_release)

    def test_equal_candidates_prefer_recording_match_and_keep_replay(self):
        release_only, recording = self._equal_candidates()
        status = self._import_lastfm([release_only, recording, ("A", 220, self.first_mbid)])
        rows = self._wait_for_listen("A", 220, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 0, "navidrome"), ("A", 220, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_equal_candidates_recording_match_first(self):
        release_only, recording = self._equal_candidates()
        status = self._import_lastfm([recording, release_only])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start)

    def test_equal_candidates_keep_conflicting_release_across_pages(self):
        release_only, recording = self._equal_candidates()
        third_release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        status = self._import_lastfm([release_only], [recording, ("A", 0, "", third_release)])
        self.assertEqual(status["status"]["count"], 1)
        self._assert_imported_release(third_release)

    def _partial_copy_plays(self):
        other, full = self._equal_candidates()
        # The second copy of the first release lacks its recording MBID.
        return full, ("A", 0, "", full[3]), other

    def test_partial_copy_keeps_later_replay(self):
        full, partial, other = self._partial_copy_plays()
        status = self._import_lastfm([full, partial, other, ("A", 220, self.first_mbid)])
        rows = self._wait_for_listen("A", 220, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 0, "navidrome"), ("A", 220, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)

    def test_partial_copy_reversed_across_pages(self):
        full, partial, other = self._partial_copy_plays()
        status = self._import_lastfm([other, partial], [full])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start)

    def test_partial_copy_with_artist_id_first(self):
        self._submit_partial_matches(release_mbid=self.second_mbid)
        artist = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        other_artist = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        status = self._import_lastfm([
            ("A", 0, "", self.second_mbid, artist),
            ("A", 0, self.first_mbid, self.second_mbid, artist),
            ("A", 0, self.first_mbid, "", other_artist),
        ])
        self.assertEqual(status["status"]["count"], 0)

    def _check_partial_ids_in_every_order(self, copies, replay=220):
        with self.app.app_context():
            importer = LastfmImporter()
            for order in permutations(copies):
                with self.subTest(order=order):
                    tracks = self._lastfm_tracks([*order, ("A", replay)])
                    plays = [importer.convert_scrobble_to_listen(track)[0] for track in tracks]
                    self.assertEqual(importer.filter_existing_listens(self.user["id"], plays), [plays[0]])

    def test_overlapping_partial_ids_keep_replay_in_every_order(self):
        self._submit_partial_matches()
        artist = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        other_artist = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        self._check_partial_ids_in_every_order([
            ("A", 0, self.first_mbid, "", artist), ("A", 0, "", self.second_mbid, artist), ("A", 0, "", "", other_artist),
        ])

    def test_full_and_partial_ids_keep_replay_in_every_order(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("A", 0, 220)
        self._wait_for_listen("A", 0, "navidrome", count=2)
        release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        other_release = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        self._check_partial_ids_in_every_order([
            ("A", 0, self.first_mbid), ("A", 0, "", release), ("A", 0, self.second_mbid, release), ("A", 0, "", other_release),
        ])

    def _submit_mixed_releases(self, release):
        self._submit_navidrome("A", 0, 210, release_mbid=release)
        self._submit_navidrome("A", 0, 220)
        self._wait_for_listen("A", 0, "navidrome", count=2)
        existing = listens.get_navidrome_listens(self.user["id"], [self.start], 0)
        self.assertEqual(len(existing), 2)
        return existing

    def test_mixed_ids_recompute_candidates_in_both_msid_orders(self):
        existing = self._submit_mixed_releases(self.second_mbid)
        artist = "00000000-0000-4000-b000-000000000066"
        other_artist = "00000000-0000-4000-b000-000000000077"
        other_release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        copies = [
            ("A", 0, "", "", artist), ("A", 0, "", self.second_mbid, other_artist),
            ("A", 0, self.first_mbid, "", other_artist), ("A", 0, self.first_mbid, other_release),
        ]
        # Use the real rows, varying only the order of ties in the database result.
        for order in permutations(existing):
            with patch.object(listens, "get_navidrome_listens", return_value=order):
                self._check_partial_ids_in_every_order(copies)

        status = self._import_lastfm([*copies, ("A", 220)])
        rows = self._wait_for_listen("A", 220, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome"), ("A", 0, "navidrome"), ("A", 220, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)
        self.assertEqual(status["latest_listened_at"], self.start + 220)
        self.assertEqual(self._import_lastfm(), status)

    def _three_row_copies(self):
        release = "bc6aff3c-9879-4e02-9177-41e85261e92d"
        other_release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        artist = "00000000-0000-4000-b000-000000000066"
        other_artist = "00000000-0000-4000-b000-000000000077"
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("A", 0, 220, recording_mbid=self.first_mbid)
        self._submit_navidrome("A", 0, 230, release_mbid=release)
        self._wait_for_listen("A", 0, "navidrome", count=3)
        return [
            ("A", 0, "", other_release, artist), ("A", 0, "", other_release, other_artist),
            ("A", 0, self.first_mbid, release), ("A", 0, self.second_mbid, "", other_artist),
        ]

    def test_three_navidrome_rows_match_compatible_copies_and_keep_replay(self):
        # Matching the third copy by recording first strands one of the two artists.
        copies = self._three_row_copies()
        status = self._import_lastfm([*copies, ("A", 240)])
        rows = self._wait_for_listen("A", 240, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome")] * 3 + [("A", 240, self.lastfm_client)])
        self.assertEqual(status["status"]["count"], 1)
        self.assertEqual(self._import_lastfm(), status)

        existing = listens.get_navidrome_listens(self.user["id"], [self.start], 0)
        for order in permutations(existing):
            with patch.object(listens, "get_navidrome_listens", return_value=order):
                self._check_partial_ids_in_every_order(copies, replay=240)

    def test_three_navidrome_rows_keep_ambiguous_copy_and_replay(self):
        # Without the fourth copy, either artist could match the recording-only row.
        copies = self._three_row_copies()[:3]
        status = self._import_lastfm([*copies, ("A", 240)])
        rows = self._wait_for_listen("A", 240, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome")] * 3 + [
            ("A", 0, self.lastfm_client), ("A", 240, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_unrelated_conflict_at_same_second_does_not_block_compatible_copies(self):
        copies = self._three_row_copies()
        self._submit_navidrome("Other", 0, 210)
        status = self._import_lastfm([
            *copies, ("Other", 0, self.first_mbid), ("Other", 0, self.second_mbid), ("A", 240),
        ])
        rows = self._wait_for_listen("A", 240, self.lastfm_client)
        self.assertCountEqual(rows, [("A", 0, "navidrome")] * 3 + [
            ("Other", 0, "navidrome"), ("Other", 0, self.lastfm_client), ("A", 240, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_mixed_ids_preserve_the_same_conflicting_recording_in_both_msid_orders(self):
        existing = self._submit_mixed_releases("bc6aff3c-9879-4e02-9177-41e85261e92d")
        artist = "00000000-0000-4000-b000-000000000066"
        other_artist = "00000000-0000-4000-b000-000000000077"
        # Once the release-only copy is assigned, the remaining copies all
        # specify artist and recording. Keep the later conflicting recording.
        history = [
            ("A", 0, "", "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"),
            ("A", 0, self.first_mbid, "", artist), ("A", 0, self.first_mbid, "", other_artist),
            ("A", 0, self.second_mbid, "", other_artist),
        ]
        with self.app.app_context():
            importer = LastfmImporter()
            plays = [importer.convert_scrobble_to_listen(track)[0] for track in self._lastfm_tracks(history)]
            for order in permutations(existing):
                with patch.object(listens, "get_navidrome_listens", return_value=order):
                    self.assertEqual(importer.filter_existing_listens(self.user["id"], plays), [plays[0]])
        self.assertEqual(self._import_lastfm(history)["status"]["count"], 1)
        self._assert_imported_recording(self.second_mbid)

    def test_partial_copy_keeps_conflicting_release_across_pages(self):
        full, partial, other = self._partial_copy_plays()
        third_release = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        status = self._import_lastfm([partial, full], [other, ("A", 0, "", third_release)])
        self.assertEqual(status["status"]["count"], 1)
        self._assert_imported_release(third_release)

    def _assert_imported_release(self, expected):
        self._wait_for_listen("A", 0, self.lastfm_client)
        releases = [
            listen.data["additional_info"]["lastfm_release_mbid"]
            for listen in listenstore_connection.store.fetch_listens(self.user)
            if listen.data["additional_info"]["submission_client"] == self.lastfm_client
        ]
        self.assertEqual(releases, [expected])

    def test_partial_matches_keep_third_recording(self):
        self._submit_partial_matches()
        third = "7d2999c6-0d3a-4881-a97e-b5fabeab3e39"
        status = self._import_lastfm([("A", 0, self.first_mbid)], [("A", 0, self.second_mbid), ("A", 0, third)])
        self._assert_imported_recording(third)
        self.assertEqual(status["status"]["count"], 1)

    def test_malformed_release_does_not_break_equivalent_recording_ids(self):
        self._submit_navidrome("A", 0, 210, recording_mbid=self.first_mbid)
        status = self._import_lastfm([
            ("A", 0, self.first_mbid, "invalid-mbid"),
            ("A", 0, self.first_mbid.upper().replace("-", ""), "invalid-mbid"),
        ])
        self.assertEqual(status["status"]["count"], 0)

    def test_malformed_release_keeps_distinct_recording_across_pages(self):
        self._submit_navidrome("A", 0, 210, recording_mbid=self.first_mbid)
        status = self._import_lastfm(
            [("A", 0, self.first_mbid), ("A", 0, self.second_mbid)],
            [("A", 0, self.first_mbid, "invalid-mbid")],
        )
        self._assert_imported_recording(self.second_mbid)
        self.assertEqual(status["status"]["count"], 1)

    def test_malformed_release_keeps_conflicting_values(self):
        self._submit_navidrome("A", 0, 210, recording_mbid=self.first_mbid)
        status = self._import_lastfm([
            ("A", 0, self.first_mbid, "invalid-one"), ("A", 0, self.first_mbid, "invalid-two"),
        ])
        self._assert_imported_release("invalid-two")
        self.assertEqual(status["status"]["count"], 1)

    def _assert_imported_recording(self, expected):
        self._wait_for_listen("A", 0, self.lastfm_client)
        ids = [
            listen.data["additional_info"]["lastfm_track_mbid"]
            for listen in listenstore_connection.store.fetch_listens(self.user)
            if listen.data["additional_info"]["submission_client"] == self.lastfm_client
        ]
        self.assertEqual(ids, [expected])

    def test_exact_copies_with_conflicting_recording_ids(self):
        self._submit_navidrome("A", 0, 300)
        tracks = self._lastfm_tracks([("A", 0, self.first_mbid), ("A", 0, self.second_mbid)])
        with self.app.app_context():
            importer = LastfmImporter()
            plays = [importer.convert_scrobble_to_listen(track)[0] for track in tracks]
            # The newer recording must survive whether or not the two plays share a page.
            self.assertEqual(importer.filter_existing_listens(self.user["id"], plays), [plays[0]])

    def test_exact_conflict_across_pages(self):
        self._submit_navidrome("A", 0, 300)
        status = self._import_lastfm([("A", 0, self.first_mbid)], [("A", 0, self.second_mbid), ("After", 600)])
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("A", 0, self.lastfm_client), ("After", 600, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_exact_partial_ids_across_pages(self):
        self._submit_navidrome("A", 0, 300)
        status = self._import_lastfm(
            [("A", 0)], [("A", 0, self.first_mbid)], [("A", 0, self.first_mbid.upper())],
            [("A", 0, self.second_mbid), ("After", 600)],
        )
        self._wait_for_listen("After", 600, self.lastfm_client)
        ids = [
            listen.data["additional_info"].get("lastfm_track_mbid")
            for listen in listenstore_connection.store.fetch_listens(self.user)
            if listen.data["additional_info"]["submission_client"] == self.lastfm_client and listen.ts_since_epoch == self.start
        ]
        self.assertEqual(ids, [self.second_mbid])
        self.assertEqual(status["status"]["count"], 2)

    def test_exact_copy_with_missing_id(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        status = self._import_lastfm([
            ("A", 0, self.first_mbid), ("A", 0), ("B", 300), ("B", 300, self.second_mbid),
        ])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start + 300)

    def _check_exact_replay(self, separate_syncs):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        # Navidrome has no recording ID. The two Last.fm plays have different IDs.
        pair = [("A", -120), ("B", 180, self.first_mbid)]
        replay = [("B", 300, self.second_mbid), ("After", 1500)]
        if separate_syncs:
            first = self._import_lastfm(pair)
            self.assertEqual(first["status"], {"state": "Synced", "count": 0})
            self.assertEqual(first["latest_listened_at"], self.start + 180)
            self._import_lastfm([])
            status = self._import_lastfm(replay)
            # The first sync already used the Navidrome B, so the later B is a replay.
            expected = [("B", 300, self.lastfm_client)]
        else:
            status = self._import_lastfm(pair, replay)
            # Within one sync the exact B wins. Keep both earlier scrobbles.
            expected = [("A", -120, self.lastfm_client), ("B", 180, self.lastfm_client)]
        rows = self._wait_for_listen("After", 1500, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 300, "navidrome"),
            *expected, ("After", 1500, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], len(expected) + 1)
        self.assertEqual(status["latest_listened_at"], self.start + 1500)

    def test_keep_exact_replay_on_next_page(self):
        self._check_exact_replay(separate_syncs=False)

    def test_keep_exact_replay_on_next_sync(self):
        self._check_exact_replay(separate_syncs=True)

    def test_keep_replay_at_page_checkpoint(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        status = self._import_lastfm(
            [("A", -120), ("B", 180, self.first_mbid), ("Other", 300)],
            [("B", 300, self.second_mbid), ("After", 600)],
        )
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 300, "navidrome"),
            ("A", -120, self.lastfm_client), ("B", 180, self.lastfm_client),
            ("Other", 300, self.lastfm_client), ("After", 600, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 4)

    def test_keep_replay_after_latest_import_api_advance(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._import_lastfm([("A", -120), ("B", 180, self.first_mbid)])
        url = self.custom_url_for("api_v1.latest_import")
        self.assert200(self.client.post(
            url, json={"ts": self.start + 230, "service": "lastfm"},
            headers={"Authorization": f"Token {self.user['auth_token']}"},
        ))
        response = self.client.get(url, query_string={"user_name": self.user["musicbrainz_id"]})
        self.assertEqual(response.json["latest_import"], self.start + 230)
        self.assertEqual(response.json["status"], {"state": "Synced", "count": 0})
        self._import_lastfm([("B", 300, self.second_mbid), ("After", 600)])
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertIn(("B", 300, "navidrome"), rows)

    def _post_latest_import_during_sync(self, offset, plays):
        # Let the importer commit just before the API writes, without relying on thread timing.
        update = listens_importer.update_latest_listened_at

        def finish_sync(*args, **kwargs):
            self._import_lastfm(plays)
            return update(*args, **kwargs)

        with patch.object(listens_importer, "update_latest_listened_at", side_effect=finish_sync):
            self.assert200(self.client.post(
                self.custom_url_for("api_v1.latest_import"), json={"ts": self.start + offset},
                headers={"Authorization": f"Token {self.user['auth_token']}"},
            ))

    def test_concurrent_latest_import_keeps_replay(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._post_latest_import_during_sync(180, [("A", -120), ("B", 180, self.first_mbid)])
        self._import_lastfm([("B", 300, self.second_mbid), ("After", 600)])
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertIn(("B", 300, "navidrome"), rows)

    def test_concurrent_latest_import_keeps_pending_play(self):
        self._submit_navidrome("A", 0, 210)
        self._post_latest_import_during_sync(90, [("A", 90)])
        self._import_lastfm([("A", 300)])
        rows = self._wait_for_listen("A", 300, self.lastfm_client)
        self.assertIn(("A", 90, self.lastfm_client), rows)

    def test_concurrent_latest_import_cannot_rewind_cursor(self):
        self._post_latest_import_during_sync(160, [("A", 180)])
        response = self.client.get(self.custom_url_for("api_v1.latest_import", user_name=self.user["musicbrainz_id"]))
        self.assert200(response)
        self.assertEqual(response.json["latest_import"], self.start + 180)

    def test_exact_match_after_unrelated_checkpoint(self):
        self._submit_navidrome("A", 0, 300)
        self._import_lastfm([("Before", -60)])
        self._wait_for_listen("Before", -60, self.lastfm_client)
        status = self._import_lastfm([("A", 0)])
        self.assertEqual(status["status"]["count"], 1)
        self.assertEqual(status["latest_listened_at"], self.start)

    def test_shifted_pair_split_across_pages(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        status = self._import_lastfm([("Before", -600), ("A", 90)], [("B", 390), ("After", 1500)])
        rows = self._wait_for_listen("After", 1500, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("Before", -600, self.lastfm_client), ("A", 0, "navidrome"),
            ("B", 300, "navidrome"), ("After", 1500, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)
        self.assertEqual(status["latest_listened_at"], self.start + 1500)

    def test_deferred_pair_after_unrelated_play_inside_window(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        status = self._import_lastfm([("Before", -120), ("A", 90)], [("B", 390), ("After", 1500)])
        rows = self._wait_for_listen("After", 1500, self.lastfm_client)
        self.assertEqual(status["status"]["count"], 2)
        self.assertCountEqual(rows, [
            ("Before", -120, self.lastfm_client), ("A", 0, "navidrome"),
            ("B", 300, "navidrome"), ("After", 1500, self.lastfm_client),
        ])

    def test_shifted_run_across_three_pages(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._submit_navidrome("C", 600, 300)
        status = self._import_lastfm([("A", -120)], [("B", 180)], [("C", 480)])
        self.assertEqual(status["status"], {"state": "Synced", "count": 0})
        self.assertEqual(status["latest_listened_at"], self.start + 480)

    def test_repeat_on_next_page_makes_previous_pair_ambiguous(self):
        plays = [("A", -120), ("B", 180), ("B", 420)]
        self._check_import([("A", 0), ("B", 300)], plays, plays, duration=300, split=2)

    def test_exact_match_on_next_page_precedes_shifted_pair(self):
        plays = [("A", -120), ("B", 180), ("B", 300)]
        self._check_import([("A", 0), ("B", 300)], plays, plays[:2], duration=300, split=2)

    def test_invalid_page_end_cannot_change_offset(self):
        plays = [("A", -120), ("B", 180), ("   ", 270), ("C", 570)]
        self._check_import([("A", 0), ("B", 300), ("C", 600)], plays, [("C", 570)], duration=300, split=3)

    def test_shifted_run_with_longer_track_on_next_page(self):
        self._submit_navidrome("A", 0, 120)
        self._submit_navidrome("B", 120, 120)
        self._submit_navidrome("C", 240, 300)
        status = self._import_lastfm([("A", 50), ("B", 170)], [("C", 290)])
        self.assertEqual(status["status"]["count"], 0)
        self.assertEqual(status["latest_listened_at"], self.start + 290)

    def test_unrelated_page_end_inside_match_window(self):
        plays = [("Other", -120), ("A", 90), ("B", 390)]
        self._check_import([("A", 0), ("B", 300)], plays, [("Other", -120)], duration=300, split=1)

    def _retry_after_page_failure(self, older, newer, *, saved_offset=None):
        """Fail the newer page once, then honour the importer's actual 'from' parameter."""
        with self.app.app_context(), requests_mock.Mocker() as mock:
            url = self.app.config["LASTFM_API_URL"]
            mock.get(f"{url}?page=1", [
                {"json": {"recenttracks": {"@attr": {"totalPages": "2"}, "track": []}}},
                {"status_code": 503},
            ])
            mock.get(f"{url}?page=2", json={"recenttracks": {"track": self._lastfm_tracks(older)}})
            importer = LastfmImporter()
            self.assertEqual(importer.process_all_users(), (0, 1))
            saved = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
            self.assertEqual(saved["latest_listened_at"], self.start + saved_offset if saved_offset is not None else 0)
            self.assertNotIn("_checkpoint", saved["status"])

            def retry(request, context):
                start = int(request.qs["from"][0]) - self.start
                remaining = [play for play in older + newer if play[1] >= start]
                return {"recenttracks": {"@attr": {"totalPages": "1"}, "track": self._lastfm_tracks(remaining)}}

            mock.get(f"{url}?page=1", json=retry)
            self.assertEqual(importer.process_all_users(), (1, 0))
        return listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)

    def test_retry_keeps_distinct_recording_at_same_second(self):
        self._submit_navidrome("A", 0, 300)
        status = self._retry_after_page_failure(
            [("A", 0, self.first_mbid)], [("A", 0, self.second_mbid), ("After", 600)],
        )
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertIn(("A", 0, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 2)

    def test_retry_preserves_shifted_pair_across_pages(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        status = self._retry_after_page_failure([("Before", -120), ("A", 90)], [("B", 390), ("After", 600)])
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("Before", -120, self.lastfm_client), ("A", 0, "navidrome"),
            ("B", 300, "navidrome"), ("After", 600, self.lastfm_client),
        ])
        self.assertEqual(status["status"]["count"], 2)

    def test_retry_rechecks_previous_neighbour_without_resubmitting(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        # A is already processed when the fetch fails, but B still needs A as evidence.
        older = [("Before", -150), ("A", 90), ("B", 390), ("X", 690), ("Y", 990), ("Z", 1150)]
        status = self._retry_after_page_failure(older, [("After", 1400)], saved_offset=90)
        rows = self._wait_for_listen("After", 1400, self.lastfm_client)
        self.assertNotIn(("B", 390, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 5)
        self.assertEqual(status["latest_listened_at"], self.start + 1400)

    def test_retry_keeps_unrelated_track_at_same_second(self):
        self._submit_navidrome("A", 0, 300)
        status = self._retry_after_page_failure(
            [("Before", -600), ("A", 0)], [("Other", 0), ("After", 600)], saved_offset=-600,
        )
        rows = self._wait_for_listen("After", 600, self.lastfm_client)
        self.assertIn(("Other", 0, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 3)

    def _check_retry_after_pending_pair(self, duration, offset=40, *, interrupt=True, advance=False):
        # The first poll holds A. Page 2 confirms A and B, then page 1 fails.
        nav = [("A", 0, 100), ("B", 100, 100), ("C", 200, duration), ("D", 680, 420), ("E", 1100, 210)]
        for title, timestamp, length in nav:
            self._submit_navidrome(title, timestamp, length)
        copies = [(title, timestamp + offset) for title, timestamp, _ in nav]
        replay = ("E", 1310 + offset)
        other = [("Other", 1600 + i * 210) for i in range(199)]
        history = [*copies, replay, *other]
        self.assertEqual(self._import_lastfm(copies[:1])["status"]["count"], 0)
        pages = []

        def response(request, context):
            start = int(request.qs["from"][0]) - self.start
            page = int(request.qs["page"][0])
            limit = int(request.qs["limit"][0])
            pages.append(page)
            if interrupt and pages == [1, 2, 1]:
                context.status_code = 503
                return {}
            tracks = self._lastfm_tracks([play for play in history if play[1] >= start])
            return {"recenttracks": {
                "@attr": {"totalPages": str((len(tracks) + limit - 1) // limit)},
                "track": tracks[(page - 1) * limit:page * limit],
            }}

        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], json=response)
            importer = LastfmImporter()
            if interrupt:
                self.assertEqual(importer.process_all_users(), (0, 1))
                self.assertEqual(pages, [1, 2, 1])
                saved = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
                self.assertEqual(saved["latest_listened_at"], self.start + copies[1][1])
                if advance:
                    listens_importer.update_latest_listened_at(
                        self.db_conn, self.user["id"], ExternalServiceType.LASTFM, self.start + 180,
                    )
            self.assertEqual(importer.process_all_users(), (1, 0))
        # The writer can split a full page into batches. Wait for all submitted plays.
        status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
        rows = self._wait_for_listen(*replay, self.lastfm_client, min_rows=len(nav) + status["status"]["count"])
        expected = [(title, timestamp, "navidrome") for title, timestamp, _ in nav]
        expected.extend((title, timestamp, self.lastfm_client) for title, timestamp in [replay, *other])
        if advance:
            # A manual advance leaves a gap in C's history. Preserve that uncertain play.
            expected.append((*copies[2], self.lastfm_client))
        self.assertCountEqual(rows, expected)
        self.assertEqual(status["status"], {"state": "Synced", "count": len(expected) - len(nav)})
        self.assertEqual(status["latest_listened_at"], self.start + other[-1][1])
        self.assertEqual(self._import_lastfm(), status)

    def test_uninterrupted_after_pending_pair(self):
        self._check_retry_after_pending_pair(321, interrupt=False)

    def test_retry_after_pending_pair_at_history_boundary(self):
        self._check_retry_after_pending_pair(320)

    def test_retry_after_pending_pair_needs_previous_history(self):
        self._check_retry_after_pending_pair(321)

    def test_retry_after_pending_pair_needs_full_window(self):
        self._check_retry_after_pending_pair(480)

    def test_retry_after_pending_pair_with_earlier_scrobbles(self):
        self._check_retry_after_pending_pair(480, offset=-40)

    def test_retry_after_pending_pair_with_external_cursor_advance(self):
        self._check_retry_after_pending_pair(480, advance=True)

    def test_empty_final_page_flushes_pending_play(self):
        status = self._import_lastfm([("A", 0)], [], [])
        self._wait_for_listen("A", 0, self.lastfm_client)
        self.assertEqual(status["status"]["count"], 1)
        self.assertEqual(status["latest_listened_at"], self.start)

    def _check_pair_after_rejected_tail(self, earlier, rejected_at):
        self._submit_navidrome("B", 210, 210)
        self._submit_navidrome("C", 420, 210)
        first = self._import_lastfm([*earlier, ("   ", rejected_at)])
        self.assertEqual(first["latest_listened_at"], self.start + rejected_at)
        status = self._import_lastfm([("B", 300), ("C", 510), ("C", 720)])
        rows = self._wait_for_listen("C", 720, self.lastfm_client)
        self.assertCountEqual([(name, ts) for name, ts, client in rows if client == self.lastfm_client],
                              [*earlier, ("C", 720)])
        self.assertEqual(status["status"]["count"], len(earlier) + 1)

    def test_rejected_tail_inside_next_match_window(self):
        # B's matching window starts at 105. The rejected title cannot compete for B.
        self._check_pair_after_rejected_tail([("Other", 0)], 106)

    def test_rejected_tail_without_valid_history(self):
        self._check_pair_after_rejected_tail([], 180)

    def test_rejected_tail_followed_by_external_cursor_advance(self):
        self._submit_navidrome("B", 210, 210)
        self._submit_navidrome("C", 420, 210)
        self._import_lastfm([("Other", 0), ("   ", 106)])
        # The importer never saw the interval up to 210. B could already have been used.
        listens_importer.update_latest_listened_at(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, self.start + 210)
        status = self._import_lastfm([("B", 300), ("C", 510), ("C", 720)])
        rows = self._wait_for_listen("C", 720, self.lastfm_client)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertIn(("C", 510, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 4)

    def test_rejected_tail_advances_next_request(self):
        status = self._import_lastfm([("A", 0), ("   ", 60)])
        self.assertEqual(status["latest_listened_at"], self.start + 60)
        self.assertEqual(status["status"]["count"], 1)
        with self.app.app_context(), requests_mock.Mocker() as mock:
            mock.get(self.app.config["LASTFM_API_URL"], json={"recenttracks": {"@attr": {"totalPages": "0"}, "track": []}})
            self.assertEqual(LastfmImporter().process_all_users(), (1, 0))
            self.assertEqual(mock.last_request.qs["from"], [str(self.start + 61)])

    def test_rejected_tail_flushes_pending_replay_across_pages(self):
        self._submit_navidrome("A", 0, 210)
        status = self._import_lastfm([("A", 0), ("A", 210)], [("x" * 2001, 270)])
        self._wait_for_listen("A", 210, self.lastfm_client)
        self.assertEqual(status["latest_listened_at"], self.start + 270)
        self.assertEqual(status["status"]["count"], 1)

    def test_rejected_tail_with_only_invalid_metadata(self):
        status = self._import_lastfm([("", 60)])
        self.assertEqual(status["latest_listened_at"], self.start + 60)
        self.assertEqual(status["status"]["count"], 0)

    def test_rejected_tail_ignores_invalid_future_timestamp(self):
        future = int(time.time()) + 86400 - self.start
        status = self._import_lastfm([("A", 0), ("   ", 60), ("Future", future)])
        self.assertEqual(status["latest_listened_at"], self.start + 60)
        status = self._import_lastfm([("B", 120)])
        self._wait_for_listen("B", 120, self.lastfm_client)
        self.assertEqual(status["status"]["count"], 2)

    def test_failed_page_fetch_does_not_skip_pending_play(self):
        self._submit_navidrome("A", 0, 300)
        with self.app.app_context(), requests_mock.Mocker() as mock:
            url = self.app.config["LASTFM_API_URL"]
            mock.get(f"{url}?page=1", [
                {"json": {"recenttracks": {"@attr": {"totalPages": "2"}, "track": []}}},
                {"status_code": 503},
            ])
            mock.get(f"{url}?page=2", json={
                "recenttracks": {"track": self._lastfm_tracks([("Before", -600), ("A", 90)])},
            })
            importer = LastfmImporter()
            self.assertEqual(importer.process_all_users(), (0, 1))
        status = listens_importer.get_import_status(self.db_conn, self.user["id"], ExternalServiceType.LASTFM)
        self.assertEqual(status["latest_listened_at"], self.start - 600)
        self._wait_for_listen("Before", -600, self.lastfm_client)
        retried = self._import_lastfm([("A", 90), ("Other", 390)], importer=importer)
        rows = self._wait_for_listen("Other", 390, self.lastfm_client)
        self.assertIn(("A", 90, self.lastfm_client), rows)
        self.assertEqual(retried["status"]["count"], 3)

    def test_reset_clears_previous_shifted_matches(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._import_lastfm([("A", -120), ("B", 180)])
        listens_importer.update_latest_listened_at(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, 0)
        status = self._import_lastfm([("B", 300)])
        self.assertEqual(status["status"]["count"], 0)

    def test_keep_replay_on_next_page_after_earlier_pair(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._submit_navidrome("C", 600, 300)
        # Both pairs could claim B. Neither is safe to discard.
        status = self._import_lastfm([("A", -120), ("B", 180)], [("B", 390), ("C", 690)])
        self.assertEqual(status["status"]["count"], 4)
        self.assertEqual(status["latest_listened_at"], self.start + 690)
        rows = self._wait_for_listen("C", 690, self.lastfm_client)
        self.assertCountEqual(rows, [
            ("A", 0, "navidrome"), ("B", 300, "navidrome"), ("C", 600, "navidrome"),
            ("A", -120, self.lastfm_client), ("B", 180, self.lastfm_client),
            ("B", 390, self.lastfm_client), ("C", 690, self.lastfm_client),
        ])

    def test_match_new_pair_when_window_starts_at_checkpoint(self):
        self._submit_navidrome("A", 0, 300)
        self._submit_navidrome("B", 300, 300)
        self._import_lastfm([("Before", -150)])
        self._wait_for_listen("Before", -150, self.lastfm_client)
        status = self._import_lastfm([("A", -120), ("B", 180)])
        self.assertEqual(status["status"]["count"], 1)
        self.assertEqual(status["latest_listened_at"], self.start + 180)

    def test_keep_replay_after_shifted_pair(self):
        self._check_import(
            navidrome=[("A", 0), ("B", 210)],
            lastfm=[("A", 90), ("B", 300), ("B", 510)],
            expected_imports=[("B", 510)],
        )

    def test_keep_full_replay_of_short_track_after_exact_match(self):
        self._check_import(
            navidrome=[("A", 0)], lastfm=[("A", 0), ("A", 94)],
            expected_imports=[("A", 94)], duration=94,
        )

    def test_matching_preserves_replay_with_only_a_timestamp_checkpoint(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        # A timestamp set by the API has no history to tell us if A was already used.
        listens_importer.update_latest_listened_at(self.db_conn, self.user["id"], ExternalServiceType.LASTFM, self.start)
        status = self._import_lastfm([("A", 90), ("B", 300), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertIn(("A", 90, self.lastfm_client), rows)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertEqual(status["status"]["count"], 3)

    def test_do_not_reuse_an_exact_match_in_the_next_sync(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        first = self._import_lastfm([("A", 0)])
        self.assertEqual(first["latest_listened_at"], self.start)

        # The second batch looks shifted by 90 seconds, but A was already matched.
        self._import_lastfm([("A", 90), ("B", 300), ("After", 900)])
        rows = self._wait_for_listen("After", 900, self.lastfm_client)
        self.assertCountEqual(
            [row for row in rows if row[0] == "A"],
            [("A", 0, "navidrome"), ("A", 90, self.lastfm_client)],
        )

    def test_keep_isolated_nearby_play(self):
        self._check_import(navidrome=[("A", 0)], lastfm=[("A", 90)], expected_imports=[("A", 90)])

    def test_keep_plays_at_half_duration(self):
        plays = [("A", 105), ("B", 315)]
        self._check_import(navidrome=[("A", 0), ("B", 210)], lastfm=plays, expected_imports=plays)

    def test_keep_plays_at_four_minute_limit(self):
        plays = [("A", 240), ("B", 840)]
        self._check_import(navidrome=[("A", 0), ("B", 600)], lastfm=plays, expected_imports=plays, duration=600)

    def test_keep_plays_without_duration(self):
        plays = [("A", 90), ("B", 300)]
        self._check_import(navidrome=[("A", 0), ("B", 210)], lastfm=plays, expected_imports=plays, duration=None)

    def test_keep_plays_with_opposite_offsets(self):
        plays = [("A", -90), ("B", 300)]
        self._check_import(navidrome=[("A", 0), ("B", 210)], lastfm=plays, expected_imports=plays)

    def test_keep_ambiguous_repeats_around_one_navidrome_play(self):
        plays = [("A", -90), ("A", 90)]
        self._check_import(navidrome=[("A", 0)], lastfm=plays, expected_imports=plays)

    def test_repeat_cannot_confirm_its_own_offset(self):
        plays = [("A", 90), ("A", 300)]
        self._check_import(navidrome=[("A", 0), ("A", 210)], lastfm=plays, expected_imports=plays)

    def test_exact_match_takes_precedence_over_shifted_pair(self):
        self._check_import(
            navidrome=[("A", 0), ("B", 210)],
            lastfm=[("A", 0), ("A", 90), ("B", 300)],
            expected_imports=[("A", 90), ("B", 300)],
        )

    def test_keep_plays_when_two_navidrome_submissions_could_match(self):
        plays = [("A", 90), ("B", 300)]
        self._check_import(navidrome=[("A", 0), ("A", 180), ("B", 390)], lastfm=plays, expected_imports=plays)

    def test_repeat_beyond_page_end_still_makes_a_match_ambiguous(self):
        self._submit_navidrome("A", 0, 210)
        self._submit_navidrome("B", 210, 210)
        self._submit_navidrome("B", 390, 210)
        # B at 300 is equally close to both plays, even though the page ends at 300.
        self._import_lastfm([("Before", -600), ("A", 90), ("B", 300)])
        rows = self._wait_for_listen("Before", -600, self.lastfm_client)
        self.assertIn(("B", 300, self.lastfm_client), rows)
        self.assertIn(("A", 90, self.lastfm_client), rows)

    def test_intervening_track_breaks_the_sequence(self):
        plays = [("A", 90), ("B", 300)]
        self._check_import(navidrome=[("A", 0), ("Other", 105), ("B", 210)], lastfm=plays, expected_imports=plays)

    def test_rejected_scrobble_breaks_the_sequence_across_pages(self):
        plays = [("A", 90), ("   ", 180), ("B", 300)]
        self._check_import([("A", 0), ("B", 210)], plays, [("A", 90), ("B", 300)], split=2)

    def test_missing_title_breaks_only_the_affected_pair(self):
        plays = [("A", 90), ("", 180), ("B", 300), ("C", 510)]
        self._check_import([("A", 0), ("B", 210), ("C", 420)], plays, [("A", 90)])

    def test_tied_lastfm_timestamp_cannot_confirm_a_shift(self):
        plays = [("Other", 90), ("A", 90), ("B", 300)]
        self._check_import([("A", 0), ("B", 210)], plays, plays, split=1)

    def test_reversed_lastfm_tie_keeps_the_same_plays(self):
        plays = [("A", 90), ("Other", 90), ("B", 300)]
        self._check_import([("A", 0), ("B", 210)], plays, plays)

    def test_tied_navidrome_timestamp_cannot_confirm_a_shift(self):
        plays = [("A", 90), ("B", 300), ("C", 510)]
        self._check_import([("A", 0), ("B", 210), ("Other", 210), ("C", 420)], plays, plays)
