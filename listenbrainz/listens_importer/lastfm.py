#!/usr/bin/python3

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import pairwise, product
from math import ceil, prod
from time import time
from uuid import UUID

import requests
from flask import current_app
from requests.adapters import HTTPAdapter
from urllib3 import Retry

from listenbrainz.db import listens as listens_db
from listenbrainz.domain.external_service import ExternalServiceError, ExternalServiceAPIError, LastfmUserNotRetryableException
from listenbrainz.domain.importer_service import ImporterService
from listenbrainz.domain.lastfm import LastfmService
from listenbrainz.listens_importer.base import ListensImporter
from listenbrainz.listenstore import LISTEN_MINIMUM_DATE
from listenbrainz.webserver import create_app
from listenbrainz.webserver.errors import ListenValidationError
from listenbrainz.webserver.views.api_tools import LISTEN_TYPE_IMPORT, \
    LISTEN_TYPE_PLAYING_NOW, validate_listened_at


@dataclass
class _PageState:
    # Navidrome submissions already used by the preceding sync.
    matched: set[tuple[int, str]]
    # Keep both sides of the page boundary, but submit each timestamp only once.
    window: list[dict] = field(default_factory=list)
    source_times: list[int] = field(default_factory=list)
    through: int | None = None
    checkpoint: dict = field(default_factory=dict)
    history_start: int = 0

    @classmethod
    def resume(cls, checkpoint: dict, cursor: int):
        """Use the same playback window at a page boundary and at a sync boundary."""
        if checkpoint.get("overlap_seconds") and checkpoint.get("cursor", cursor) != cursor:
            # The user advanced the cursor during a failed import. The old overlap
            # no longer covers the interval up to the new cursor.
            checkpoint = {"navidrome": checkpoint.get("navidrome", [])}
        recent = checkpoint.get("recent", [])
        # An externally advanced cursor or an older importer may supply only a
        # timestamp. We cannot rule out competitors before that point.
        history_start = cursor - checkpoint.get("overlap_seconds", 0)
        # Rejected tracks advance the cursor without appearing in recent.
        saved_cursor = checkpoint.get("cursor", recent[-1]["listened_at"] if recent else None)
        if saved_cursor == cursor:
            history_start = checkpoint.get("history_start", history_start)
        return cls(
            matched={tuple(key) for key in checkpoint.get("navidrome", [])},
            window=list(reversed(recent)),
            source_times=[play["listened_at"] for play in recent],
            through=cursor if recent or checkpoint.get("overlap_seconds") else None,
            checkpoint=checkpoint,
            history_start=history_start,
        )

    @property
    def pending(self) -> dict | None:
        if "expires" in self.checkpoint:
            return self.checkpoint["recent"][-1]
        return None

    def record_timestamps(self, tracks: list[dict]) -> None:
        """Keep dated scrobbles, including rejected ones, for the buffered interval."""
        if self.source_times:
            # An entirely rejected page can still share its last second with the next page.
            start = min((s["listened_at"] for s in self.window), default=max(self.source_times))
            self.source_times = [ts for ts in self.source_times if ts >= start]
        for track in tracks:
            if "date" not in track:
                continue
            listen = {"listened_at": track["date"]["uts"]}
            try:
                validate_listened_at(listen)
            except ListenValidationError:
                continue
            self.source_times.append(listen["listened_at"])


class BaseLastfmImporter(ListensImporter):

    def __init__(self, name: str, user_friendly_name: str, service: ImporterService, api_base_url: str, api_key: str):
        super(BaseLastfmImporter, self).__init__(
            name=name,
            user_friendly_name=user_friendly_name,
            service=service,
        )
        self.api_base_url = api_base_url
        self.api_key = api_key

    @staticmethod
    def convert_scrobble_to_listen(scrobble):
        """ Converts data retrieved from the last.fm API into a listen. """
        track_name = scrobble.get("name")
        track_mbid = scrobble.get("mbid")

        artist = scrobble.get("artist", {})
        artist_name = artist.get("#text")
        artist_mbid = artist.get("mbid")

        album = scrobble.get("album")
        album_name = album.get("#text")
        album_mbid = album.get("mbid")

        if "date" in scrobble:
            listened_at = int(scrobble["date"]["uts"])
            listen_type = LISTEN_TYPE_IMPORT
            listen = {"listened_at": listened_at}
        else:
            # todo: check now playing @attr
            listen_type = LISTEN_TYPE_PLAYING_NOW
            listen = {}

        if not track_name or not artist_name:
            return None, None

        track_metadata = {
            "artist_name": artist_name,
            "track_name": track_name,
        }
        if album_name:
            track_metadata["release_name"] = album_name

        additional_info = {
            "submission_client": "ListenBrainz lastfm importer v2"
        }
        if track_mbid:
            additional_info["lastfm_track_mbid"] = track_mbid
        if artist_mbid:
            additional_info["lastfm_artist_mbid"] = artist_mbid
        if album_mbid:
            additional_info["lastfm_release_mbid"] = album_mbid

        if additional_info:
            track_metadata["additional_info"] = additional_info

        listen["track_metadata"] = track_metadata
        return listen, listen_type


    @staticmethod
    def _unexpected_response_error(response) -> ExternalServiceAPIError:
        """ Build the error for a response that is not a usable API reply.

        The message is emailed to the user and shown on their import page, so an
        empty body or HTML page (such as a Cloudflare challenge) is summarised
        instead of left blank or included in full.
        """
        body = response.text.strip()
        if not body:
            body = f"received an empty response (HTTP {response.status_code})"
        elif body.startswith("<") or "html" in response.headers.get("Content-Type", ""):
            body = f"received an HTML page instead of an API response (HTTP {response.status_code})"
        return ExternalServiceAPIError("Error from the API while getting listens: %s" % body)

    def get_user_recent_tracks(self, session, user, page):
        """ Get user's recently played tracks from last.fm api. """
        latest_listened_at = user["latest_listened_at"] or LISTEN_MINIMUM_DATE
        params = {
            "method": "user.getrecenttracks",
            "format": "json",
            "api_key": self.api_key,
            "limit": 200,
            "user": user["external_user_id"],
            "from": int(latest_listened_at.timestamp()) + 1,
            "page": page
        }
        response = session.get(self.api_base_url, params=params)
        match response.status_code:
            case 200:
                try:
                    data = response.json()
                except requests.exceptions.JSONDecodeError:
                    raise self._unexpected_response_error(response)
                if "error" in data:
                    # Libre.fm uses code 7 for both empty ranges and missing users; delegate
                    # interpretation so the service-specific importer can distinguish them.
                    if isinstance(data["error"], dict) and str(data["error"].get("code")) == "7":
                        return self.handle_no_tracks_error(session, user)
                    raise ExternalServiceAPIError("Error from the API while getting listens: %s" % data.get("message", data["error"]))
                # Libre.fm returns a single dict instead of a list when there is
                # only one track; normalize to always be a list.
                if "recenttracks" in data:
                    tracks = data["recenttracks"].get("track")
                    if isinstance(tracks, dict):
                        data["recenttracks"]["track"] = [tracks]
                return data
            case 404:
                raise LastfmUserNotRetryableException("Last.FM user with username %s not found" % (params["user"],))
            case 429:
                raise ExternalServiceError("Encountered a rate limit.")
            case 400 | 403:
                try:
                    data = response.json()
                except requests.exceptions.JSONDecodeError:
                    raise self._unexpected_response_error(response)
                if "error" in data and data.get("error") == 17:
                    raise LastfmUserNotRetryableException(
                        "Please disable privacy mode in the settings of your Last.fm account to allow importing listens."
                    )
                raise self._unexpected_response_error(response)
            case _:
                raise self._unexpected_response_error(response)

    def handle_no_tracks_error(self, session, user):
        """ Called when the API returns error code 7 for recent tracks. By default this is
        treated as an empty range; subclasses can override it to tell an empty range apart
        from other causes, such as a missing user. """
        return {"recenttracks": {"@attr": {"totalPages": "0"}, "track": []}}

    def get_total_pages(self, session, user):
        response = self.get_user_recent_tracks(session, user, page=1)
        return int(response["recenttracks"]["@attr"]["totalPages"])

    def filter_existing_listens(self, user_id: int, listens: list[dict], after: int = 0,
                                *, state: _PageState | None = None, more_pages: bool = False) -> list[dict]:
        return listens

    def process_one_user(self, user: dict) -> int:
        """ Get recently played songs for this user and submit them to ListenBrainz.

        Returns:
            the number of recently played listens imported for the user
        """
        imported_listen_count = 0

        if not user.get("external_user_id"):
            raise LastfmUserNotRetryableException("Last.fm/Libre.fm username is empty")

        status = user["status"] or {}
        initial_imported_listens = status.get("count", 0)
        # Keep the expected database cursor separate from the fixed Last.fm request range.
        claim = user.copy()

        def save_progress(state, *, batch=None, now_playing=None, timestamp=None, checkpoint=None,
                          error=None, retry=True) -> bool:
            nonlocal imported_listen_count
            # Fetch and match outside the lock. A settings change can invalidate even an empty page.
            with self.service.guard_import(claim) as current:
                if not current:
                    return False
                if now_playing is not None:
                    self.submit_listens_to_listenbrainz(user, [now_playing], listen_type=LISTEN_TYPE_PLAYING_NOW)
                    imported_listen_count += 1
                if batch:
                    self.submit_listens_to_listenbrainz(user, batch, listen_type=LISTEN_TYPE_IMPORT)
                    imported_listen_count += len(batch)
                latest = datetime.fromtimestamp(timestamp, timezone.utc) if timestamp is not None else None
                self.service.update_status(
                    user["user_id"], state, initial_imported_listens + imported_listen_count,
                    latest_listened_at=latest, checkpoint=checkpoint, error_message=error, retry=retry,
                )
                if latest is not None:
                    claim["latest_listened_at"] = latest
                # Finish a guarded write on shutdown without fetching another page.
                return not (self._shutdown_requested and self.service.import_guard_active)

        if not save_progress("Importing"):
            return 0

        try:
            session = requests.Session()
            session.mount(
                "https://",
                HTTPAdapter(max_retries=Retry(
                    total=3,
                    backoff_factor=1,
                    allowed_methods=["GET"],
                    # retry on 400 because last.fm wraps some service errors in 400 errors
                    status_forcelist=[400, 413, 429, 500, 502, 503, 504]
                ))
            )

            cursor = int(user["latest_listened_at"].timestamp()) if user["latest_listened_at"] else 0
            checkpoint = status.get("_checkpoint", {})
            state = _PageState.resume(checkpoint, cursor)
            # Keep "from" fixed for the whole sync, including the page count. After an
            # interruption, reread the overlap as evidence without submitting it twice.
            after = cursor - state.checkpoint.get("overlap_seconds", 0)
            if after < cursor:
                user = {**user, "latest_listened_at": datetime.fromtimestamp(after, timezone.utc)}

            pages = self.get_total_pages(session, user)
            for page in range(pages, 0, -1):
                current_app.logger.info("Processing page %s", page)
                response = self.get_user_recent_tracks(session, user, page)
                tracks = response["recenttracks"]["track"]
                now_playing_listen, listens, latest_listened_at = self.parse_and_validate_listen_items(
                    self.convert_scrobble_to_listen, tracks
                )
                state.record_timestamps(tracks)

                batch = self.filter_existing_listens(user["user_id"], listens, after, state=state, more_pages=page > 1)
                if state.through is not None:
                    latest_listened_at = state.through
                elif not listens:
                    latest_listened_at = None
                advance = latest_listened_at is not None and latest_listened_at > cursor
                if not save_progress("Importing", batch=batch, now_playing=now_playing_listen,
                                     timestamp=latest_listened_at if advance else None,
                                     checkpoint=state.checkpoint if advance else None):
                    return imported_listen_count
                if advance:
                    cursor = latest_listened_at
                current_app.logger.info('imported %d listens for %s', len(batch), user["musicbrainz_id"])

            # A successful poll can have no dated plays, including zero pages.
            batch = None
            checkpoint = None
            if state.pending is not None and time() >= state.checkpoint["expires"]:
                # An exact submission may have arrived while we waited for another scrobble.
                batch = self.filter_existing_listens(user["user_id"], [state.pending.copy()], state=_PageState(state.matched))
                del state.checkpoint["expires"]
                checkpoint = state.checkpoint
            save_progress("Synced", batch=batch, checkpoint=checkpoint)
            return imported_listen_count
        except (LastfmUserNotRetryableException, ExternalServiceAPIError) as e:
            retry = isinstance(e, ExternalServiceAPIError)
            if not save_progress("Error", error=str(e), retry=retry):
                return imported_listen_count
            self.notify_new_error(user, str(e), retry=retry)
            raise

    def process_all_users(self):
        result = super().process_all_users()
        self.exclude_error = not self.exclude_error
        return result


class LastfmImporter(BaseLastfmImporter):

    MAX_OFFSET_SECONDS = 4 * 60
    # Two scrobbles competing for one submission can be two offsets apart.
    # The adjacent pair needed to confirm a shift can span another two offsets.
    OVERLAP_SECONDS = 4 * MAX_OFFSET_SECONDS

    def __init__(self):
        super().__init__(
            name="LastfmImporter",
            user_friendly_name="Last.fm",
            service=LastfmService(),
            api_key=current_app.config["LASTFM_API_KEY"],
            api_base_url=current_app.config["LASTFM_API_URL"],
        )

    def _release_on_shutdown(self, signum, frame):
        # Releasing claims commits on the same connection as the account lock.
        # Let process_all_users release them after this batch commits or rolls back.
        if self.service.import_guard_active:
            self._shutdown_requested = True
            return
        super()._release_on_shutdown(signum, frame)

    @staticmethod
    def _matches_navidrome(scrobble: dict, existing: dict) -> bool:
        for field in ("artist_name", "track_name", "release_name"):
            if (scrobble.get(field) or "").lower() != (existing.get(field) or "").lower():
                return False

        info = scrobble["additional_info"]
        submitted = existing["additional_info"]
        try:
            if info.get("lastfm_artist_mbid") and submitted.get("artist_mbids"):
                if UUID(info["lastfm_artist_mbid"]) not in map(UUID, submitted["artist_mbids"]):
                    return False
            for lastfm_key, key in (("lastfm_track_mbid", "recording_mbid"), ("lastfm_release_mbid", "release_mbid")):
                if info.get(lastfm_key) and submitted.get(key) and UUID(info[lastfm_key]) != UUID(submitted[key]):
                    return False
        except (AttributeError, TypeError, ValueError):
            # Keep the play if a supplied MBID cannot be compared.
            return False
        return True

    @staticmethod
    def _scrobble_ids(metadata: dict) -> dict:
        info = metadata["additional_info"]
        keys = ("lastfm_artist_mbid", "lastfm_track_mbid", "lastfm_release_mbid")
        ids = {}
        for key in keys:
            value = info.get(key)
            if not value:
                continue
            try:
                ids[key] = UUID(value)
            except (AttributeError, TypeError, ValueError):
                # Keep malformed values comparable without affecting the other IDs.
                ids[key] = value
        return ids

    @staticmethod
    def _duration_seconds(metadata: dict) -> float:
        info = metadata["additional_info"]
        if "duration_ms" in info:
            ms = info["duration_ms"]
            return ms / 1000 if isinstance(ms, int) and ms > 0 else 0
        seconds = info.get("duration")
        return seconds if isinstance(seconds, int) and seconds > 0 else 0

    def _match_window(self, metadata: dict) -> float:
        # A replay can already qualify as a listen at half duration or four minutes.
        return min(self._duration_seconds(metadata) / 2, self.MAX_OFFSET_SECONDS)

    def _page_end(self, times: list[int]) -> int:
        """Return the first unresolved index, keeping each second on a single side."""
        cutoff = times[-1] - self.OVERLAP_SECONDS
        for left, right in pairwise(times):
            # No candidate or corroborating pair can cross this gap.
            if right - left > 2 * self.MAX_OFFSET_SECONDS:
                cutoff = max(cutoff, left)
        return bisect_right(times, cutoff)

    def filter_existing_listens(self, user_id: int, listens: list[dict], after: int = 0,
                                *, state: _PageState | None = None, more_pages: bool = False) -> list[dict]:
        """Prefer direct Navidrome submissions while preserving uncertain Last.fm plays."""
        if state is None:
            state = _PageState(set(), history_start=after)
        listens = listens + state.window
        if not listens and (more_pages or not state.source_times):
            return []

        # Last.fm returns newest first. Resolve ties oldest first, just as we process pages.
        order = sorted(reversed(range(len(listens))), key=lambda i: listens[i]["listened_at"])
        times = [listens[i]["listened_at"] for i in order]
        previous = state.through
        state.window = []
        if more_pages:
            boundary = self._page_end(times)
            start = times[boundary] - self.OVERLAP_SECONDS
            state.window = [s for s in listens if s["listened_at"] >= start]
            through = times[boundary - 1] if boundary else None
        else:
            # Only after the final page can we advance past rejected metadata without skipping pending plays.
            through = max(state.source_times or times)
        if through is None or (previous is not None and through <= previous):
            # Keep the pending play until we can commit a newer timestamp.
            state.window = listens
            state.through = previous if previous is not None else after
            return []
        state.through = through

        pending = state.pending
        existing = listens_db.get_navidrome_listens(user_id, times, self.MAX_OFFSET_SECONDS)
        metadata = [listens[i]["track_metadata"] for i in order]
        # The overlap supplies competing plays, but its first repeat may have
        # lost its predecessor. Never reconsider decisions through the cursor.
        resolved = previous if previous is not None else after
        exact, shifted, defer_tail = self._match_scrobbles(existing, metadata, times, state, resolved)

        # A previous sync can supply evidence from before this request's 'from'.
        # A retry must reread that history too, without resubmitting it.
        overlap = min(self.OVERLAP_SECONDS, through - state.history_start) if more_pages else 0
        checkpoint = {"cursor": through, "overlap_seconds": overlap} if overlap else {}
        reserved = {key for key in state.matched if key[0] > through - overlap}
        skip = exact | shifted.keys()
        if more_pages:
            if boundary - 1 in shifted:
                checkpoint["confirmed"] = existing[shifted[boundary - 1]].key
        else:
            reserved.update(existing[j].key for j in shifted.values() if existing[j].timestamp > through)
            # A candidate can only compete with plays up to two offsets away.
            # Retain their metadata so unrelated songs never count as repeats.
            checkpoint["cursor"] = through
            checkpoint["history_start"] = max(state.history_start, through - 2 * self.MAX_OFFSET_SECONDS)
            checkpoint["recent"] = [
                {"listened_at": ts, "track_metadata": track}
                for ts, track in zip(times, metadata) if ts > checkpoint["history_start"]
            ]
            tail = len(times) - 1
            # A rejected title advances the cursor, but the last valid play is
            # still accounted for. Only a match at the cursor can extend a pair.
            if tail in shifted and checkpoint["recent"]:
                checkpoint["confirmed"] = existing[shifted[tail]].key
            elif checkpoint["recent"] and times[tail] <= resolved and state.checkpoint.get("confirmed"):
                checkpoint["confirmed"] = state.checkpoint["confirmed"]
            elif defer_tail:
                checkpoint["expires"] = time() + 2 * self.MAX_OFFSET_SECONDS
                skip.add(tail)
        if reserved:
            checkpoint["navidrome"] = sorted(reserved)
        state.checkpoint = checkpoint

        duplicates = {order[i] for i in skip}
        return [s for i, s in enumerate(listens) if i not in duplicates and s["listened_at"] <= through
                and (previous is None or s["listened_at"] > previous or s is pending)]

    def _match_scrobbles(self, existing: list[listens_db.NavidromeListen], scrobbles: list[dict], times: list[int],
                         state: _PageState, after: int) -> tuple[set[int], dict[int, int], bool]:
        """Resolve exact copies, then unique adjacent pairs, then the unresolved tail."""
        exact_candidates = {}
        candidates = []
        for j, submission in enumerate(existing):
            if submission.key in state.matched:
                continue
            timestamp, metadata = submission.timestamp, submission.metadata
            window = self._match_window(metadata)
            start = bisect_left(times, timestamp - window)
            end = bisect_right(times, timestamp + window)
            nearby = []
            has_exact = False
            for i in range(start, end):
                offset = times[i] - timestamp
                if not self._matches_navidrome(scrobbles[i], metadata):
                    continue
                if offset == 0:
                    exact_candidates.setdefault(i, []).append(j)
                    has_exact = True
                elif abs(offset) < window:
                    nearby.append((i, j, offset))
            if not has_exact:
                candidates.extend(nearby)

        exact = self._exact_matches(existing, scrobbles, exact_candidates)
        # Count prior plays as competitors before excluding completed imports.
        # Only a pending play or the last confirmed match can extend a sequence.
        first = bisect_right(times, after)
        if state.pending is not None:
            first = bisect_left(times, state.pending["listened_at"])
        # Index by Last.fm position. A shift needs a single candidate in both
        # directions, with enough history to see the whole matching window.
        by_scrobble = Counter(i for i, _, _ in candidates)
        by_submission = Counter(j for _, j, _ in candidates)
        unique = {
            i: (j, offset) for i, j, offset in candidates
            if i >= first and i not in exact and by_scrobble[i] == by_submission[j] == 1
            and existing[j].timestamp - self._match_window(existing[j].metadata) >= state.history_start
        }
        confirmed = state.checkpoint.get("confirmed")
        if confirmed and first and times[first - 1] == after:
            for j, submission in enumerate(existing):
                if submission.key == tuple(confirmed):
                    unique[first - 1] = j, after - submission.timestamp
                    break
        if not unique:
            return exact, {}, False

        source_times = sorted(state.source_times or times)
        navidrome_counts = Counter(play.timestamp for play in existing)

        def can_pair(j: int, offset: int) -> bool:
            """Use the same adjacency checks for confirmed and competing pairs."""
            left, right = existing[j], existing[j + 1]
            start, end = left.timestamp, right.timestamp
            if navidrome_counts[start] != 1 or navidrome_counts[end] != 1:
                return False
            # Count both endpoints so ties and rejected plays between them break the sequence.
            if bisect_right(source_times, end + offset) - bisect_left(source_times, start + offset) != 2:
                return False
            return self._can_pair(left, right, offset)

        # Apply the same rule whether the next track is here or in the next sync.
        # A distinct, unambiguous track can start a pair after an interruption.
        # A repeat can only start one if the preceding play was already matched.
        starts = {}
        shifted = {}
        for i in sorted(unique):
            prev = i - 1
            # A pending play already passed this check in the preceding sync.
            if (prev in by_scrobble and prev not in exact and prev not in shifted
                    and times[i] - times[prev] <= 2 * self.MAX_OFFSET_SECONDS
                    and (prev >= first or not (confirmed or state.pending is not None))
                    and not self._different_tracks(scrobbles[prev], scrobbles[i])):
                continue
            j, offset = unique[i]
            starts[i] = (j, offset)
            if unique.get(i + 1) == (j + 1, offset) and can_pair(j, offset):
                shifted[i] = j
                shifted[i + 1] = j + 1

        tail = len(times) - 1
        defer_tail = (
            tail in starts and tail not in shifted
            and times[tail] == state.through and state.source_times.count(state.through) == 1
        )
        prev = tail - 1
        if defer_tail and prev >= first and prev not in unique and prev not in exact:
            j, offset = starts[tail]
            # Release both plays only if a pending match became ambiguous or
            # two viable pairs compete for the same Navidrome submission.
            if (prev, j - 1, offset) in candidates and can_pair(j - 1, offset):
                pending_conflict = prev == first and state.pending is not None
                competing_pair = any(
                    k < prev and submission == j - 1 and starts.get(k - 1) == (submission - 1, shift)
                    and can_pair(submission - 1, shift)
                    for k, submission, shift in candidates
                )
                defer_tail = not (pending_conflict or competing_pair)
        return exact, shifted, defer_tail

    @staticmethod
    def _competing_copies(candidates: dict[int, list[int]]):
        """Group copies linked by shared submissions, isolating unrelated tracks at the same second."""
        by_submission = defaultdict(set)
        for i, matches in candidates.items():
            for j in matches:
                by_submission[j].add(i)

        while by_submission:
            _, todo = by_submission.popitem()
            group = set()
            while todo:
                i = todo.pop()
                group.add(i)
                for j in candidates[i]:
                    if j in by_submission:
                        todo.update(by_submission.pop(j) - group)
            yield group

    def _exact_matches(self, existing: list[listens_db.NavidromeListen], scrobbles: list[dict],
                       candidates: dict[int, list[int]]) -> set[int]:
        """Share an exact Navidrome submission only between compatible copies."""
        exact = set()
        for group in self._competing_copies(candidates):
            if len(group) == 1:
                exact.update(group)
                continue
            copies = {i: self._scrobble_ids(scrobbles[i]) for i in group}
            pending = copies
            known = defaultdict(dict)
            while pending:
                match = self._next_exact_match(existing, candidates, pending, known)
                if match is None:
                    # A preferred match can strand a copy that needs that particular row.
                    if self._has_unique_assignment(copies, candidates):
                        exact.update(pending)
                    break
                i, j = match
                known[j].update(pending[i])
                # Identical copies contribute the same evidence. Resolve them together.
                exact.update(k for k in pending if j in candidates[k] and pending[k] == pending[i])
                pending = {k: ids for k, ids in pending.items() if k not in exact}
        return exact

    @staticmethod
    def _has_unique_assignment(copies: dict[int, dict], candidates: dict[int, list[int]]) -> bool:
        """Only override a partial match if exactly one consistent assignment covers every copy."""
        choices = [candidates[i] for i in copies]
        # Bound the fallback for large same-second groups. Keep uncertain plays on overflow.
        if prod(map(len, choices)) > 4096:
            return False
        found = False
        for assignment in product(*choices):
            known = defaultdict(dict)
            for j, ids in zip(assignment, copies.values()):
                if any(known[j].get(key, value) != value for key, value in ids.items()):
                    break
                known[j].update(ids)
            else:
                if found:
                    return False
                found = True
        return found

    @staticmethod
    def _next_exact_match(existing: list[listens_db.NavidromeListen], candidates: dict[int, list[int]],
                          pending: dict[int, dict], known: dict[int, dict]) -> tuple[int, int] | None:
        """Choose a scrobble and submission using only the remaining compatible matches."""
        # Each assignment can remove options and change which ID fields still compete.
        options = {}
        fields = defaultdict(set)
        for i, ids in pending.items():
            scores = {}
            for j in candidates[i]:
                if any(known[j].get(key, value) != value for key, value in ids.items()):
                    continue
                info = existing[j].metadata["additional_info"]
                scores[j] = (
                    len(known[j].keys() & ids.keys()),
                    "lastfm_track_mbid" in ids and bool(info.get("recording_mbid")),
                    "lastfm_release_mbid" in ids and bool(info.get("release_mbid")),
                    "lastfm_artist_mbid" in ids and bool(info.get("artist_mbids")),
                )
                if ids:
                    fields[j].add(tuple(ids))
            if scores:
                options[i] = scores

        choices = []
        for i, scores in options.items():
            best = max(scores.values())
            matches = [j for j, score in scores.items() if score == best]
            # A tie is safe only when the rows are interchangeable for every remaining copy.
            if len(matches) > 1 and any(len({other.get(j) for j in matches}) > 1 for other in options.values()):
                continue
            # Resolve forced and fuller matches first. Use playback order for like-for-like conflicts.
            ids = pending[i]
            mixed = ()
            if len(ids) > 1 and any(len(fields[j]) > 1 for j in scores):
                mixed = tuple((key, str(value)) for key, value in ids.items())
            choices.append((len(scores), len(matches), -len(ids), mixed, i, matches[0]))
        return min(choices)[-2:] if choices else None

    @staticmethod
    def _different_tracks(first: dict, second: dict) -> bool:
        return any(first[key].lower() != second[key].lower() for key in ("artist_name", "track_name"))

    def _can_pair(self, first: listens_db.NavidromeListen, second: listens_db.NavidromeListen, offset: int) -> bool:
        # Round only the gap limit to timestamp precision. Both query windows must still touch.
        gap = second.timestamp - first.timestamp
        return (0 < gap <= min(ceil(self._duration_seconds(first.metadata)), 2 * self.MAX_OFFSET_SECONDS)
                and abs(offset) < self._match_window(second.metadata)
                and self._different_tracks(first.metadata, second.metadata))


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        importer = LastfmImporter()
        importer.main()
