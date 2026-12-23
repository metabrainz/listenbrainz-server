"""Assign stable integer IDs to MBIDs and keep both directions available through publication."""

import logging
from contextlib import ExitStack, contextmanager

from listenbrainz.clickhouse.query_worker.listens.aggregates import temporary_table
from listenbrainz.clickhouse.query_worker.popularity_queries import artists, recordings, release_groups
from listenbrainz.clickhouse.query_worker.popularity_queries.schema import MAPPINGS


logger = logging.getLogger(__name__)

# Each query returns one row per distinct MBID in the selected listens.
KEY_SOURCES = {
    "artist": (artists.OBSERVED_MBIDS, "artist_metadata_cache"),
    "recording": (recordings.OBSERVED_MBIDS, recordings.CACHE),
}


def _resolve_new_mbids(entity, observed, cache, incremental) -> str:
    """Look up only new MBIDs. A cache miss leaves matched_id NULL for negative ID assignment."""
    mbid = f"{entity}_mbid"
    exclude = ""
    if incremental:
        exclude = f"LEFT ANTI JOIN (SELECT {mbid} FROM popularity_saved_{entity}_keys) AS saved USING ({mbid})"
    return f"""
        ENGINE = MergeTree ORDER BY tuple() AS
        SELECT {mbid}, matched_id
          FROM ({observed}) AS seen
          {exclude}
          ALL LEFT JOIN (
              SELECT {mbid}, toNullable({entity}_id) AS matched_id FROM {cache}
          ) AS known USING ({mbid})
    """


def _complete_mapping(client, entity, incremental) -> str:
    """Combine cache hits, new negative IDs and the assignments kept from the previous publication."""
    offset = 0
    previous = ""
    if incremental:
        saved = f"popularity_saved_{entity}_keys"
        offset = client.command(f"SELECT greatest(0, -toInt64(min({entity}_id))) FROM {saved}")
        previous = f"UNION ALL SELECT {entity}_mbid, {entity}_id FROM {saved}"

    # Number only cache misses, starting below the lowest saved ID. Materialize the assignment
    # once because rowNumberInAllBlocks() has no stable order across queries.
    return f"""
        ENGINE = MergeTree ORDER BY {entity}_id AS
        SELECT {entity}_mbid, assumeNotNull(matched_id) AS {entity}_id
          FROM popularity_new_keys WHERE matched_id IS NOT NULL
        UNION ALL
        SELECT {entity}_mbid, -accurateCast(rowNumberInAllBlocks() + 1 + {offset}, 'Int32')
          FROM popularity_new_keys WHERE matched_id IS NULL
        {previous}
    """


def _validate_mapping(client, entity):
    """Check that converting back to MBIDs cannot lose rows or multiply counts."""
    total, ids, mbids, missing = client.query(f"""
        SELECT count(), uniqExact({entity}_id), uniqExact({entity}_mbid), countIf({entity}_id < 0)
          FROM popularity_{entity}_keys
    """).first_row
    if ids != total or mbids != total:
        raise ValueError(f"Ambiguous popularity {entity} mapping")
    logger.info("Popularity %s: %d keys, %d negative IDs", entity, total, missing)


@contextmanager
def staged_mappings(client, incremental):
    """Keep the four lookup tables available until the caller finishes exporting MBIDs."""
    with ExitStack() as tables:
        for entity, (observed, cache) in KEY_SOURCES.items():
            if client.command(f"SELECT countIf({entity}_id <= 0) FROM {cache}"):
                raise ValueError(f"Expected positive MusicBrainz IDs in {cache}")
            new_keys = _resolve_new_mbids(entity, observed, cache, incremental)
            with temporary_table(client, "popularity_new_keys", new_keys):
                mapping = _complete_mapping(client, entity, incremental)
                tables.enter_context(temporary_table(client, f"popularity_{entity}_keys", mapping))
            _validate_mapping(client, entity)

        if client.command("SELECT countIf(release_group_id <= 0) FROM release_group_membership_cache"):
            raise ValueError("Expected positive MusicBrainz release group IDs")
        with temporary_table(client, "popularity_observed_releases", release_groups.observed_releases(incremental)):
            membership = release_groups.membership(client)
            tables.enter_context(temporary_table(client, "popularity_group_membership", membership))
        groups = release_groups.group_keys(incremental)
        tables.enter_context(temporary_table(client, "popularity_release_group_keys", groups))
        _validate_mapping(client, "release_group")
        yield


def save_mappings(client):
    """Keep integer assignments and release group membership for the next incremental refresh."""
    for name in MAPPINGS:
        client.command(f"ALTER TABLE popularity_saved_{name} REPLACE PARTITION tuple() FROM popularity_{name} "
                       "SETTINGS max_partition_size_to_drop = 0")
