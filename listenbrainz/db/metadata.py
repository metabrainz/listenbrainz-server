from uuid import UUID

import psycopg2
import psycopg2.extras
from sqlalchemy import text

from listenbrainz.db.model.metadata import RecordingMetadata, ArtistMetadata, ReleaseGroupMetadata
from listenbrainz.webserver.views.api_tools import MAX_ITEMS_PER_GET
from typing import List


def fixup_mbids_to_artists(row):
    """ Add artist mbid to the artists data retrieved from recording or release group cache """
    for (mbid, artist) in zip(row["artist_mbids"], row["artist_data"]["artists"]):
        artist["artist_mbid"] = str(mbid)
    return row


def get_metadata_for_recording(listens_conn, recording_mbid_list: List[str]) -> List[RecordingMetadata]:
    """ Get a list of recording Metadata objects for a given recording in descending order of their creation.
        The list of recordings cannot exceed `~db.metadata.MAX_ITEMS_PER_GET` per call.
        If the number of items exceeds this limit, ValueError will be raised. Data is sorted according
        to recording_mbid

        Args:
            listens_conn: listens database connection
            recording_mbid_list: A list of recording_mbids to fetch metadata for

        Returns:
            A list of RecordingMetadata objects
    """

    recording_mbid_list = tuple(recording_mbid_list)
    if len(recording_mbid_list) > MAX_ITEMS_PER_GET:
        raise ValueError("Too many recording mbids passed in.")

    query = """SELECT *
                 FROM mapping.mb_metadata_cache
                WHERE recording_mbid in %s
             ORDER BY recording_mbid"""

    with listens_conn.connection.cursor(cursor_factory=psycopg2.extras.DictCursor) as curs:
        curs.execute(query, (recording_mbid_list, ))
        data = []
        for row in curs.fetchall():
            row = fixup_mbids_to_artists(row)
            data.append(RecordingMetadata(**row))
        return data


def get_metadata_for_release_group(listens_conn, release_group_mbid_list: List[str]) -> List[ReleaseGroupMetadata]:
    """ Get a list of release_group Metadata objects for a given release_group in descending order of their creation.
        The list of release groups cannot exceed `~db.metadata.MAX_ITEMS_PER_GET` per call.
        If the number of items exceeds this limit, ValueError will be raised. Data is sorted according
        to release_group_mbid

        Args:
            release_group_mbid_list: A list of release_group_mbids to fetch metadata for

        Returns:
            A list of ReleaseGroupMetadata objects
    """

    release_group_mbid_list = tuple(release_group_mbid_list)
    if len(release_group_mbid_list) > MAX_ITEMS_PER_GET:
        raise ValueError("Too many recording mbids passed in.")

    query = """SELECT *
                 FROM mapping.mb_release_group_cache
                WHERE release_group_mbid in %s
             ORDER BY release_group_mbid"""

    with listens_conn.connection.cursor(cursor_factory=psycopg2.extras.DictCursor) as curs:
        curs.execute(query, (release_group_mbid_list, ))
        data = []
        for row in curs.fetchall():
            row = fixup_mbids_to_artists(row)
            data.append(ReleaseGroupMetadata(**row))
        return data


def get_cached_release_group_mbids(listens_conn, mbids: list[UUID]) -> set[UUID]:
    """Return the IDs which can be opened on a ListenBrainz album page."""
    if not mbids:
        return set()

    return set(listens_conn.execute(text("""
        SELECT release_group_mbid
          FROM mapping.mb_release_group_cache
         WHERE release_group_mbid = ANY(CAST(:mbids AS uuid[]))
    """), {"mbids": mbids}).scalars())


def get_metadata_for_artist(listens_conn, artist_mbid_list: List[str]) -> List[ArtistMetadata]:
    """ Get a list of artist Metadata objects for a given recording in descending order of their creation.
        The list of artists cannot exceed `~db.metadata.MAX_ITEMS_PER_GET` per call.
        If the number of items exceeds this limit, ValueError will be raised. Data is sorted according
        to recording_mbid

        Args:
            artist_mbid_list: A list of artist_mbids to fetch metadata for

        Returns:
            A list of ArtistMetadata objects
    """

    artist_mbid_list = tuple(artist_mbid_list)
    if len(artist_mbid_list) > MAX_ITEMS_PER_GET:
        raise ValueError("Too many artist mbids passed in.")

    query = """SELECT *
                 FROM mapping.mb_artist_metadata_cache
                WHERE artist_mbid in %s
             ORDER BY artist_mbid"""

    with listens_conn.connection.cursor(cursor_factory=psycopg2.extras.DictCursor) as curs:
        curs.execute(query, (artist_mbid_list, ))
        return [ArtistMetadata(**dict(row)) for row in curs.fetchall()]
