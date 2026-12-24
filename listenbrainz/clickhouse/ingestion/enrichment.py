"""Resolve one canonical ClickHouse row per accepted listen in a bounded batch."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from listenbrainz.clickhouse.ingestion.listen_source import listen_source
from listenbrainz.db.listen_mapping import LISTEN_MAPPING_QUERY, RECORDING_LOOKUP_QUERY, normalize_lookup


class InvalidListenBatch(ValueError):
    """A malformed source delivery can be quarantined without retrying SQL."""


def _optional_uuid(value):
    # Old submissions can contain malformed optional MBIDs. The play and its
    # submitted names remain valid even when that identifier cannot be resolved.
    try:
        return str(UUID(str(value))) if value else None
    except ValueError:
        return None


def _submitted_row(listen, *, require_event_id):
    try:
        if listen.get("schema_version", 1) != 1:
            raise ValueError("unsupported schema version")
        if listen.get("kind", "insert") != "insert":
            raise ValueError("expected an accepted listen")
        track = listen["track_metadata"]
        extra = track.get("additional_info") or {}
        row = {
            "kind": "listen",
            "schema_version": 1,
            "user_id": listen["user_id"],
            "listened_at_us": listen["listened_at_us"],
            "created_us": listen["created_us"],
            "recording_msid": str(UUID(str(listen["recording_msid"]))),
            "artist_name": track["artist_name"],
            "recording_name": track["track_name"],
            "release_name": track.get("release_name"),
            "artist_credit_id": None,
            "artist_credit_mbids": [],
            "release_mbid": _optional_uuid(extra.get("release_mbid")),
            "recording_mbid": _optional_uuid(extra.get("recording_mbid")),
            "listen_source": listen_source(extra),
        }
        if not all(type(row[field]) is int for field in ("user_id", "listened_at_us", "created_us")):
            raise ValueError("integer user and timestamp fields required")
        if not 0 <= row["user_id"] < 2**31:
            raise ValueError("user_id is outside the listens database integer range")
        if not all(isinstance(row[field], str) for field in ("artist_name", "recording_name")):
            raise ValueError("artist and recording names must be strings")
        if row["release_name"] is not None and not isinstance(row["release_name"], str):
            raise ValueError("release name must be a string")
        if require_event_id or "event_id" in listen:
            event_id = listen["event_id"]
            if type(event_id) is not int or not 0 < event_id < 2**64:
                raise ValueError("expected a positive source event ID")
            row["event_id"] = event_id
        credits = extra.get("artist_mbids") or []
        if isinstance(credits, list):
            row["artist_credit_mbids"] = [mbid for credit in credits if (mbid := _optional_uuid(credit))]
        return row
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise InvalidListenBatch(f"Invalid listen in ingestion batch: {exc}") from exc


def _search_recordings(connection, rows, fuzzy_mapper):
    """Search each distinct submitted credit/title once, retaining every listen."""
    names = {(r["artist_name"], r["recording_name"]) for r in rows}
    if not names:
        return {}
    lookups = {name: normalize_lookup("".join(name)) for name in names}
    keys = set(lookups.values()) - {""}
    exact = {}
    if keys:
        query = RECORDING_LOOKUP_QUERY.format(table="mapping.canonical_musicbrainz_data", lookup_param=":lookup_strings")
        result = connection.execute(text(query), {"lookup_strings": list(keys)})
        exact = {r["combined_lookup"]: r for r in result.mappings()}

    output = {}
    for name, key in lookups.items():
        hit = exact.get(key)
        if hit is None and fuzzy_mapper is not None:
            hit = fuzzy_mapper.search(*name)
        if hit is not None:
            output[name] = {
                "artist_name": hit["artist_credit_name"],
                "recording_name": hit["recording_name"],
                "release_name": hit["release_name"],
                "artist_credit_id": hit["artist_credit_id"],
                "artist_credit_mbids": [str(mbid) for mbid in hit["artist_mbids"]],
                "release_mbid": str(hit["release_mbid"]) if hit["release_mbid"] else None,
                "recording_mbid": str(hit["recording_mbid"]),
            }
    return output


def enrich_listens(connection: Connection, listens: list[dict], *, search_missing=False, fuzzy_mapper=None,
                   require_event_id=False) -> list[dict]:
    """Batch-resolve cached mappings for a page; live consumers also try cache misses."""
    if not isinstance(listens, list):
        raise InvalidListenBatch("Expected a list of accepted listens")
    rows = [_submitted_row(listen, require_event_id=require_event_id) for listen in listens]
    if not rows:
        return []

    keys = {(row["user_id"], row["recording_msid"]) for row in rows}
    users, msids = zip(*keys)
    cached = connection.execute(text(LISTEN_MAPPING_QUERY), {"user_ids": list(users), "recording_msids": list(msids)})
    mappings = {(r["user_id"], r["recording_msid"]): r for r in cached.mappings()}
    missing = []
    for row in rows:
        mapping = mappings[row["user_id"], row["recording_msid"]]
        if mapping["artist_credit_id"] is not None:
            row.update(
                artist_credit_id=mapping["artist_credit_id"],
                artist_credit_mbids=mapping["m_artist_credit_mbids"] or [],
                artist_name=mapping["m_artist_name"],
                recording_name=mapping["m_recording_name"],
                recording_mbid=mapping["m_recording_mbid"],
                release_mbid=mapping["m_release_mbid"],
                release_name=mapping["m_release_name"],
            )
        elif search_missing and mapping["search_missing"]:
            missing.append(row)
    if missing:
        matches = _search_recordings(connection, missing, fuzzy_mapper)
        for row in missing:
            match = matches.get((row["artist_name"], row["recording_name"]))
            if match:
                row.update(match)
    return rows
