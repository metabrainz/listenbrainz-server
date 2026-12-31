import collections
import datetime
from typing import Dict, List, Optional
from uuid import UUID

import sqlalchemy
import orjson
from sqlalchemy import text

from listenbrainz.db.model import playlist as model_playlist
from listenbrainz.db import user as db_user
from listenbrainz.db.exceptions import InvalidUser
from listenbrainz.db.model.playlist import Playlist
from listenbrainz.db.recording import load_recordings_from_mbids_with_redirects
from listenbrainz.db.year_in_music import LAST_FM_FOUNDING_YEAR, get_max_year

TROI_BOT_USER_ID = 12939
TROI_BOT_DEBUG_USER_ID = 19055
LISTENBRAINZ_USER_ID = 23944
DELETED_USER_ID = 2615344
DELETED_USER_NAME = "deleted_lb_user"

SEARCH_PLAYLIST_SORTS = {
    "relevance": "mp.name_similarity DESC, mp.description_similarity DESC",
    "dateCreated": "pl.created DESC",
    "dateUpdated": "pl.last_updated DESC NULLS LAST, pl.created DESC",
    "title": "pl.name ASC",
    "creator": "pl.creator_id ASC",
}
MAX_PLAYLIST_TAG_LENGTH = 40
MAX_TAGS_PER_PLAYLIST = 50


def get_recommendation_patches():
    """Troi patches shown on the recommendations page, including published Year in Music playlists."""
    return ('daily-jams', 'weekly-jams', 'weekly-exploration') + tuple(
        patch
        for year in range(get_max_year(), LAST_FM_FOUNDING_YEAR - 1, -1)
        for patch in (
            f'top-discoveries-of-{year}',
            f'top-missed-recordings-of-{year}',
        )
    )


def get_by_mbid(db_conn, playlist_id: str, load_recordings: bool = True) -> Optional[model_playlist.Playlist]:
    """Get a playlist given its mbid

    Arguments:
        db_conn: database connection
        playlist_id: the uuid of a playlist to get
        load_recordings: If true, load the recordings for the playlist too

    Raises:
        ValueError: if playlist_id isn't a valid uuid

    Returns:
        a ``model_playlist.Playlist``, or ``None`` if no such Playlist with the
        given id exists
    """
    query = text("""
        SELECT pl.id
             , pl.mbid
             , pl.creator_id
             , pl.name
             , pl.description
             , pl.public
             , pl.created
             , pl.last_updated
             , pl.copied_from_id
             , pl.created_for_id
             , pl.additional_metadata
             , copy.mbid as copied_from_mbid
          FROM playlist.playlist AS pl
     LEFT JOIN playlist.playlist AS copy
            ON pl.copied_from_id = copy.id
         WHERE pl.mbid = :mbid""")
    result = db_conn.execute(query, {"mbid": playlist_id})
    obj = result.mappings().first()
    if not obj:
        return None
    obj = dict(obj)
    user_id = obj['creator_id']
    user = db_user.get(db_conn, user_id)
    try:
        obj['creator'] = user['musicbrainz_id']
    except TypeError:
        obj['creator'] = DELETED_USER_NAME

    if obj['created_for_id']:
        created_for_user = db_user.get(db_conn, obj['created_for_id'])
        if created_for_user:
            obj['created_for'] = created_for_user['musicbrainz_id']

    if load_recordings:
        playlist_map = get_recordings_for_playlists(db_conn, [obj['id']])
        obj['recordings'] = playlist_map.get(obj['id'], [])
    else:
        obj['recordings'] = []
    playlist_collaborator_ids = get_collaborators_for_playlists(db_conn, [obj['id']])
    collaborator_ids_list = playlist_collaborator_ids.get(obj['id'], [])
    obj['collaborator_ids'] = collaborator_ids_list
    obj['collaborators'] = get_collaborators_names_from_ids(db_conn, collaborator_ids_list)

    tags_map = get_tags_for_playlists(db_conn, [obj['id']])
    obj['tags'] = tags_map.get(obj['id'], [])

    return model_playlist.Playlist.parse_obj(obj)


def get_playlists_for_user(db_conn, user_id: int, include_private: bool = False,
                           load_recordings: bool = False, count: int = 0, offset: int = 0,
                           tags: Optional[List[str]] = None, include_tags: bool = False):
    """Get all playlists that a user created

    Arguments:
        db_conn: database connection
        user_id: The user to find playlists for
        include_private: If True, include all playlists by a user, including private ones. The count of
                         playlists returned will include private playlists if True
        load_recordings: If true, load the recordings for the playlist too
        count: Return max count number of playlists, for pagination purposes. If omitted, return all.
        offset: Return playlists starting at offset, for pagination purposes. Default 0.

    Raises:

    Returns:
        A tuple of (Playlists created by the given user, total number of playlists for a user)

    """

    if count == 0:
        count = None

    params = {"creator_id": user_id, "count": count, "offset": offset}
    where_public = ""
    if not include_private:
        where_public = "AND pl.public = :public"
        params["public"] = True
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT pl.id
             , pl.mbid
             , pl.creator_id
             , pl.name
             , pl.description
             , pl.public
             , pl.created
             , pl.last_updated
             , pl.copied_from_id
             , pl.created_for_id
             , pl.additional_metadata
             , copy.mbid as copied_from_mbid
          FROM playlist.playlist AS pl
          {tag_join}
     LEFT JOIN playlist.playlist AS copy
            ON pl.copied_from_id = copy.id
         WHERE pl.creator_id = :creator_id
               {where_public}
      ORDER BY pl.created DESC
         LIMIT :count
        OFFSET :offset""")

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(
        db_conn, result, load_recordings, include_tags=include_tags
    )

    # Now fetch the count of playlists
    params = {"creator_id": user_id}
    where_public = ""
    if not include_private:
        where_public = "AND public = :public"
        params["public"] = True
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT COUNT(*)
          FROM playlist.playlist pl
               {tag_join}
         WHERE pl.creator_id = :creator_id
               {where_public}
    """)
    count = db_conn.execute(query, params).fetchone()[0]

    return playlists, count


def get_recommendation_playlists_for_user(db_conn, user_id: int):
    """Get all recommendation playlists that have been created for the user

    Arguments:
        db_conn: database connection
        user_id: The user to find playlists for

    Returns:
        A list of playlists

    """

    params = {
        "creator_id": (LISTENBRAINZ_USER_ID, TROI_BOT_USER_ID),
        "created_for_id": user_id,
        "patches": get_recommendation_patches(),
    }
    query = text(f"""
           SELECT pl.id
                , pl.mbid
                , pl.name
                , pl.description
                , pl.creator_id
                , pl.created
                , pl.public
                , pl.created
                , pl.last_updated
                , pl.copied_from_id
                , pl.created_for_id
                , pl.additional_metadata
            FROM playlist.playlist pl
           WHERE pl.additional_metadata->'algorithm_metadata'->>'source_patch' IN :patches
             AND created_for_id = :created_for_id
             AND creator_id IN :creator_id
        ORDER BY pl.created DESC""")

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(db_conn, result, False)

    return playlists


def _playlist_resultset_to_model(db_conn, result, load_recordings, include_tags: bool = False):
    """Parse the result of an sql query to get playlists

    Fill in related data (username, created_for username) and collaborators
    """
    playlists = []
    user_id_map = {}
    for row in result.mappings():
        row = dict(row)

        creator_id = row.get("creator_id")
        if creator_id is None:
            continue
        if creator_id not in user_id_map:
            user_id_map[creator_id] = db_user.get(db_conn, creator_id)
        if user_id_map[creator_id] is None:
            continue
        row["creator"] = user_id_map[creator_id]["musicbrainz_id"]

        created_for_id = row.get("created_for_id")
        if created_for_id and created_for_id not in user_id_map:
            user_id_map[created_for_id] = db_user.get(db_conn, created_for_id)
        if created_for_id and user_id_map.get(created_for_id) is None:
            continue
        if created_for_id:
            row["created_for"] = user_id_map[created_for_id]["musicbrainz_id"]

        row["recordings"] = []
        playlist = model_playlist.Playlist.parse_obj(row)
        playlists.append(playlist)

    playlist_ids = [p.id for p in playlists]
    if playlist_ids:
        if load_recordings:
            playlist_recordings = get_recordings_for_playlists(db_conn, playlist_ids)
            for p in playlists:
                p.recordings = playlist_recordings.get(p.id, [])
        playlist_collaborator_ids = get_collaborators_for_playlists(db_conn, playlist_ids)
        for p in playlists:
            p.collaborator_ids = playlist_collaborator_ids.get(p.id, [])
            p.collaborators = get_collaborators_names_from_ids(db_conn, p.collaborator_ids)
        if include_tags:
            playlist_tags = get_tags_for_playlists(db_conn, playlist_ids)
            for p in playlists:
                p.tags = playlist_tags.get(p.id, [])

    return playlists


def _metadata_for_db(metadata: Optional[dict]) -> str:
    """Tags live in playlist.playlist_tag, so they are never stored in additional_metadata."""
    if isinstance(metadata, dict):
        metadata = {k: v for k, v in metadata.items() if k != "tags"}
    return orjson.dumps(metadata or {}).decode("utf-8")


def normalize_playlist_tag(tag: str) -> Optional[str]:
    if tag is None:
        return None
    tag = " ".join(tag.strip().split()).lower()
    if not tag:
        return None
    if len(tag) > MAX_PLAYLIST_TAG_LENGTH:
        return None
    return tag


def _normalize_playlist_tags(tags: Optional[List[str]]) -> List[str]:
    if not tags:
        return []
    normalized = []
    for tag in tags:
        n = normalize_playlist_tag(tag)
        if n:
            normalized.append(n)
    # preserve order but remove duplicates
    return list(dict.fromkeys(normalized))


def _validate_playlist_tags(tags: List[str]) -> List[str]:
    """Normalize tags for storage, raising ValueError for an empty list, empty tags or tags that are too long."""
    if not tags:
        raise ValueError("No valid tags submitted.")
    normalized = []
    for tag in tags:
        n = normalize_playlist_tag(tag)
        if n is None:
            if not tag.strip():
                raise ValueError("Tag values cannot be empty.")
            raise ValueError("Please keep tag length to %d characters or less." % MAX_PLAYLIST_TAG_LENGTH)
        normalized.append(n)
    return list(dict.fromkeys(normalized))


def _build_tag_filter(tags: Optional[List[str]], params: dict):
    normalized = _normalize_playlist_tags(tags)
    if not normalized:
        return "", ""

    params["tags"] = tuple(normalized)
    params["tag_count"] = len(normalized)

    cte_body = """tagged_playlists AS (
        SELECT playlist_id
          FROM playlist.playlist_tag
         WHERE tag IN :tags
      GROUP BY playlist_id
        HAVING COUNT(DISTINCT tag) = :tag_count
    )"""
    join = "JOIN tagged_playlists tp ON tp.playlist_id = pl.id"
    return cte_body, join


def _assemble_with_clause(tag_cte_body: str = "", rest: Optional[str] = None) -> str:
    parts = [p for p in (tag_cte_body, rest) if p]
    if not parts:
        return ""
    return f"WITH {',\n'.join(parts)}\n"


def add_tags_to_playlist(db_conn, playlist_id: int, tags: List[str]) -> int:
    """Add tags to a playlist. Raises ValueError if a tag is invalid or the playlist would exceed
    MAX_TAGS_PER_PLAYLIST tags."""
    normalized = _validate_playlist_tags(tags)

    # Lock the playlist row so concurrent additions see each other's tags when checking the limit.
    # Every path below must commit or roll back to release it.
    try:
        db_conn.execute(
            text("SELECT 1 FROM playlist.playlist WHERE id = :playlist_id FOR UPDATE"),
            {"playlist_id": playlist_id},
        )
        existing_query = text("""
            SELECT tag
              FROM playlist.playlist_tag
             WHERE playlist_id = :playlist_id
        """)
        existing_tags = {
            row.tag for row in db_conn.execute(existing_query, {"playlist_id": playlist_id})
        }
        new_tags = [tag for tag in normalized if tag not in existing_tags]
        if not new_tags:
            db_conn.rollback()
            return 0

        if len(existing_tags) + len(new_tags) > MAX_TAGS_PER_PLAYLIST:
            raise ValueError(
                "Cannot add more than %d tags to a playlist." % MAX_TAGS_PER_PLAYLIST
            )

        query = text("""
            INSERT INTO playlist.playlist_tag (playlist_id, tag)
            SELECT :playlist_id, t.tag
              FROM unnest(:tags) AS t(tag)
            ON CONFLICT DO NOTHING
        """)
        result = db_conn.execute(query, {"playlist_id": playlist_id, "tags": new_tags})
        db_conn.commit()
        return result.rowcount or 0
    except BaseException:
        db_conn.rollback()
        raise


def remove_tag_from_playlist(db_conn, playlist_id: int, tag: str) -> int:
    
    tag = normalize_playlist_tag(tag)
    if not tag:
        return 0

    query = text("""
        DELETE FROM playlist.playlist_tag
              WHERE playlist_id = :playlist_id
                AND tag = :tag
    """)
    result = db_conn.execute(query, {"playlist_id": playlist_id, "tag": tag})
    db_conn.commit()
    return result.rowcount or 0


def get_tags_for_playlists(db_conn, playlist_ids: List[int]) -> Dict[int, List[str]]:
    if not playlist_ids:
        return {}

    query = text("""
        SELECT playlist_id
             , array_agg(tag ORDER BY tag) AS tags
          FROM playlist.playlist_tag
         WHERE playlist_id IN :playlist_ids
      GROUP BY playlist_id
    """)
    result = db_conn.execute(query, {"playlist_ids": tuple(playlist_ids)})
    ret: Dict[int, List[str]] = {}
    for row in result.fetchall():
        ret[row.playlist_id] = row.tags or []
    return ret


def get_tags_for_user(db_conn, user_id: int, include_private: bool = False,
                      collaborated_only: bool = False):
    """Tags on the user's own playlists, or on playlists they collaborate on, with playlist counts."""
    if collaborated_only:
        owner_filter = """JOIN playlist.playlist_collaborator pc
            ON pl.id = pc.playlist_id
         WHERE pc.collaborator_id = :user_id"""
    else:
        owner_filter = "WHERE pl.creator_id = :user_id"
    where_public = "" if include_private else "AND pl.public = true"
    query = text(f"""
        SELECT pt.tag
             , COUNT(DISTINCT pt.playlist_id) AS count
          FROM playlist.playlist_tag pt
          JOIN playlist.playlist pl
            ON pl.id = pt.playlist_id
          {owner_filter}
               {where_public}
      GROUP BY pt.tag
      ORDER BY pt.tag
    """)
    rows = db_conn.execute(query, {"user_id": user_id}).mappings().all()
    return [dict(r) for r in rows]


def get_playlists_created_for_user(db_conn, user_id: int, load_recordings: bool = False,
                                   count: int = 0, offset: int = 0, tags: Optional[List[str]] = None,
                                   include_tags: bool = False):
    """Get all playlists that were created for a user by bots

    Arguments:
        db_conn: database connection
        user_id
        load_recordings
        count: Return max count number of playlists, for pagination purposes. If omitted, return all.
        offset: Return playlists starting at offset, for pagination purposes. Default 0.

    Raises:

    Returns:

    """

    if count == 0:
        count = None

    params = {"created_for_id": user_id, "count": count, "offset": offset}
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT pl.id
             , pl.mbid
             , pl.creator_id
             , pl.name
             , pl.description
             , pl.public
             , pl.created
             , pl.last_updated
             , pl.copied_from_id
             , pl.created_for_id
             , pl.additional_metadata
             , copy.mbid as copied_from_mbid
          FROM playlist.playlist AS pl
          {tag_join}
     LEFT JOIN playlist.playlist AS copy
            ON pl.copied_from_id = copy.id
         WHERE pl.created_for_id = :created_for_id
      ORDER BY pl.created DESC
         LIMIT :count
        OFFSET :offset""")

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(
        db_conn, result, load_recordings, include_tags=include_tags
    )

    # Fetch the total count of playlists
    params = {"created_for_id": user_id}
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT COUNT(*)
          FROM playlist.playlist pl
               {tag_join}
         WHERE pl.created_for_id = :created_for_id
    """)
    count = db_conn.execute(query, params).fetchone()[0]

    return playlists, count


def get_playlists_collaborated_on(db_conn, user_id: int, include_private: bool = False,
                                  load_recordings: bool = False, count: int = 0, offset: int = 0,
                                  tags: Optional[List[str]] = None, include_tags: bool = False):
    """Get playlists that this user doesn't own, but is a collaborator on.
    Playlists are ordered by creation date.

    Arguments:
        db_conn: database connection
        user_id: The user id
        load_recordings: If True, also return recordings for each playlist
        include_private: If True, include all playlists by a user, including private ones. The count of
                 playlists returned will include private playlists if True
        count: Return this many playlists. If 0, return all playlists
        offset: if set, get playlists from this offset

    Returns:
        a tuple (playlists, total_playlists)
    """
    if count == 0:
        count = None

    params = {"collaborator_id": user_id, "count": count, "offset": offset}
    where_public = ""
    if not include_private:
        where_public = "AND pl.public = :public"
        params["public"] = True
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT pl.id
             , pl.mbid
             , pl.creator_id
             , pl.name
             , pl.description
             , pl.public
             , pl.created
             , pl.last_updated
             , pl.copied_from_id
             , pl.created_for_id
             , pl.additional_metadata
             , copy.mbid as copied_from_mbid
          FROM playlist.playlist AS pl
          {tag_join}
     LEFT JOIN playlist.playlist AS copy
            ON pl.copied_from_id = copy.id
     LEFT JOIN playlist.playlist_collaborator
            ON pl.id = playlist_collaborator.playlist_id
         WHERE playlist.playlist_collaborator.collaborator_id = :collaborator_id
               {where_public}
      ORDER BY pl.created DESC
         LIMIT :count
        OFFSET :offset""")

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(
        db_conn, result, load_recordings, include_tags=include_tags
    )

    # Fetch the total count of playlists
    params = {"collaborator_id": user_id}
    where_public = ""
    if not include_private:
        where_public = "AND pl.public = :public"
        params["public"] = True
    tag_cte_body, tag_join = _build_tag_filter(tags, params)
    query = sqlalchemy.text(f"""
        {_assemble_with_clause(tag_cte_body)}
        SELECT COUNT(*)
          FROM playlist.playlist pl
          {tag_join}
          JOIN playlist.playlist_collaborator pc
            ON pl.id = pc.playlist_id
         WHERE pc.collaborator_id = :collaborator_id
               {where_public}
    """)
    count = db_conn.execute(query, params).fetchone()[0]

    return playlists, count


def search_playlists_for_user(
    db_conn,
    user_id: int,
    query: str,
    count: int = 0,
    offset: int = 0,
    viewer_id: Optional[int] = None,
    include_global: bool = False,
    playlist_type: Optional[str] = None,
    sort: str = "relevance",
    tags: Optional[List[str]] = None,
    include_tags: bool = False,
):
    """
    Search for playlists associated with a user by name or description.

    Arguments:
        db_conn: database connection
        user_id: The user id whose playlists are being searched
        query: The search query
        count: Return this many playlists. If 0, return all playlists
        offset: if set, get playlists from this offset
        viewer_id: Controls visibility filtering.
            - If set to ``None`` (default), only public playlists are returned.
            - If set to a user id, include private playlists that the viewer can access.
            - If set to the same as ``user_id``, all associated playlists are visible.
        include_global: If True, also include all public playlists globally in addition to
            the user's associated playlists. Default: False.
        playlist_type: Restrict which playlists are searched.
            - ``None``: search playlists the user created, or collaborates on.
            - ``"owned"``: search only playlists created by the user.
            - ``"collaborative"``: search only playlists the user collaborates on.
        sort: How to order search results. One of ``relevance``, ``dateCreated``,
            ``dateUpdated``, ``title``, or ``creator``. Default: ``relevance``.
        tags: If set, only return playlists that have all of the given tags .

    Returns:
        a tuple (playlists, total_playlists)
    """
    if count == 0:
        count = None

    order_clause = SEARCH_PLAYLIST_SORTS.get(sort, SEARCH_PLAYLIST_SORTS["relevance"])

    params = {
        "query": query,
        "count": count,
        "offset": offset,
        "user_id": user_id,
        "viewer_id": viewer_id,
    }
    tag_cte_body, tag_join = _build_tag_filter(tags, params)

    # When viewer_id = user_id, visibility is automatically satisfied for associated playlists
    # (if user is creator/collaborator/created_for, they can see it)
    # So we only need to check visibility when viewer_id != user_id
    if viewer_id == user_id:
        # Viewer is the same as the user - no additional visibility check needed
        visibility_condition = "TRUE"
    elif viewer_id is None:
        # Anonymous viewer - only public playlists
        visibility_condition = "pl.public = true"
    else:
        # Different viewer - check visibility
        visibility_condition = """
            (
                pl.public = true
                OR pl.creator_id = :viewer_id
                OR EXISTS (
                    SELECT 1
                      FROM playlist.playlist_collaborator pc_view
                     WHERE pc_view.playlist_id = pl.id
                       AND pc_view.collaborator_id = :viewer_id
                )
            )
        """

    # Build the association condition based on the requested playlist type.
    if playlist_type == "collaborative":
        association_condition = """\
            EXISTS (
                SELECT 1
                  FROM playlist.playlist_collaborator pc_target
                 WHERE pc_target.playlist_id = pl.id
                   AND pc_target.collaborator_id = :user_id
            )
        """
    elif playlist_type == "owned":
        association_condition = "pl.creator_id = :user_id"
    else:
        global_condition = "OR pl.public = true" if include_global else ""
        association_condition = f"""\
            (
                pl.creator_id = :user_id
             OR pl.created_for_id = :user_id
             OR EXISTS (
                    SELECT 1
                      FROM playlist.playlist_collaborator pc_target
                     WHERE pc_target.playlist_id = pl.id
                       AND pc_target.collaborator_id = :user_id
                ) {global_condition}
            )
        """

    candidate_ctes = f"""candidate_playlists AS (
        SELECT pl.id
             , similarity(pl.name, :query) AS name_similarity
             , similarity(COALESCE(pl.description, ''), :query) AS description_similarity
          FROM playlist.playlist AS pl
          {tag_join}
         WHERE {association_condition}
           AND {visibility_condition}
    ),
    matched_playlists AS (
        SELECT id, name_similarity, description_similarity
          FROM candidate_playlists
         WHERE name_similarity > 0.1
            OR description_similarity > 0.1
    )"""

    query = text(f"""
    {_assemble_with_clause(tag_cte_body, candidate_ctes)}
    SELECT pl.id
         , pl.mbid
         , pl.creator_id
         , pl.name
         , pl.description
         , pl.public
         , pl.created
         , pl.last_updated
         , pl.copied_from_id
         , pl.created_for_id
         , pl.additional_metadata
         , copy.mbid as copied_from_mbid
         , mp.name_similarity
         , mp.description_similarity
      FROM matched_playlists mp
      JOIN playlist.playlist pl
        ON pl.id = mp.id
 LEFT JOIN playlist.playlist AS copy
        ON pl.copied_from_id = copy.id
  ORDER BY {order_clause}
     LIMIT :count
    OFFSET :offset
    """)

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(
        db_conn, result, False, include_tags=include_tags
    )

    # Fetch the total count of playlists
    # Reuse the same visibility condition logic
    total_count = 0
    candidate_count_cte = f"""candidate_playlists AS (
        SELECT pl.id
             , similarity(pl.name, :query) AS name_similarity
             , similarity(COALESCE(pl.description, ''), :query) AS description_similarity
          FROM playlist.playlist AS pl
          {tag_join}
         WHERE {association_condition}
           AND {visibility_condition}
    )
    SELECT COUNT(*)
      FROM candidate_playlists
     WHERE name_similarity > 0.1
        OR description_similarity > 0.1
    """
    query = text(_assemble_with_clause(tag_cte_body, candidate_count_cte))
    result = db_conn.execute(query, params)
    row = result.fetchone()
    if row:
        total_count = row[0]

    return playlists, total_count


def search_playlist(db_conn, query: str, count: int = 0, offset: int = 0):
    """
    Search for playlists by name or description

    Arguments:
        db_conn: database connection
        query: The search query
        count: Return this many playlists. If 0, return all playlists
        offset: if set, get playlists from this offset

    Returns:
        a tuple (playlists, total_playlists)
    """

    if count == 0:
        count = None

    params = {"query": query, "count": count, "offset": offset}
    query = text(f"""
    WITH playlist_similarities AS (
        SELECT pl.id
             , pl.mbid
             , pl.creator_id
             , pl.name
             , pl.description
             , pl.public
             , pl.created
             , pl.last_updated
             , pl.copied_from_id
             , pl.created_for_id
             , pl.additional_metadata
             , copy.mbid as copied_from_mbid
             , similarity(pl.name, :query) AS name_similarity
             , similarity(pl.description, :query) AS description_similarity
          FROM playlist.playlist AS pl
     LEFT JOIN playlist.playlist AS copy
            ON pl.copied_from_id = copy.id
        WHERE pl.public = true
    )
    SELECT *
      FROM playlist_similarities
     WHERE name_similarity > 0.1
        OR description_similarity > 0.1
  ORDER BY name_similarity DESC, description_similarity DESC
     LIMIT :count
    OFFSET :offset
    """)

    result = db_conn.execute(query, params)
    playlists = _playlist_resultset_to_model(db_conn, result, False)

    # Fetch the total count of playlists
    total_count = 0
    query = text(f"""
    WITH playlist_similarities AS (
        SELECT similarity(pl.name, :query) AS name_similarity
             , similarity(pl.description, :query) AS description_similarity
          FROM playlist.playlist AS pl
        WHERE pl.public = true
    )
    SELECT COUNT(*)
      FROM playlist_similarities
     WHERE name_similarity > 0.1
        OR description_similarity > 0.1
    """)
    result = db_conn.execute(query, params)
    row = result.fetchone()
    if row:
        total_count = row[0]

    return playlists, total_count


def get_collaborators_for_playlists(db_conn, playlist_ids: List[int]):
    """Get all of the collaborators for the given playlists

    Args:
        db_conn: database connection
        playlist_ids: a list of playlist ids to get collaborator information for

    Return:
        a dictionary of {playlist_id: [collaborator_ids]}
    """
    if not playlist_ids:
        return {}

    query = text("""
        SELECT playlist_id
             , array_agg(collaborator_id) AS collaborator_ids
          FROM playlist.playlist_collaborator
         WHERE playlist_id in :playlist_ids
      GROUP BY playlist_id""")
    result = db_conn.execute(query, {"playlist_ids": tuple(playlist_ids)})
    ret = {}
    for row in result.fetchall():
        ret[row.playlist_id] = row.collaborator_ids
    return ret


def get_recordings_for_playlists(db_conn, playlist_ids: List[int]):
    """ Get all recordings for the given playlists """

    query = text("""
        SELECT id
             , playlist_id
             , position
             , mbid
             , added_by_id
             , created
          FROM playlist.playlist_recording
         WHERE playlist_id IN :playlist_ids
      ORDER BY playlist_id, position
    """)
    result = db_conn.execute(query, {"playlist_ids": tuple(playlist_ids)})
    user_id_map = {}
    playlist_recordings_map = collections.defaultdict(list)
    for row in result.mappings():
        row = dict(row)
        added_by_id = row["added_by_id"]
        if added_by_id not in user_id_map:
            # TODO: Do this lookup in bulk
            user_id_map[added_by_id] = db_user.get(db_conn, added_by_id)
        try:
            row["added_by"] = user_id_map[added_by_id]["musicbrainz_id"]
        except TypeError:
            row["added_by"] = DELETED_USER_NAME

        playlist_recording = model_playlist.PlaylistRecording.parse_obj(row)
        playlist_recordings_map[playlist_recording.playlist_id].append(playlist_recording)
    for playlist_id in playlist_ids:
        if playlist_id not in playlist_recordings_map:
            playlist_recordings_map[playlist_id] = []
    return dict(playlist_recordings_map)

def get_recordings_count_for_playlist(db_conn, playlist_id: int):
    """ Get a count of recordings for a given playlist.

    Arguments:
        db_conn: database connection
        playlist_id: Numerical sequential id of a playlist (NOT its UUID)

    Returns:
        an integer of the number of recordings in the playlist """

    query = text("""
        SELECT COUNT(*)
          FROM playlist.playlist_recording
         WHERE playlist_id = :playlist_id
    """)
    result = db_conn.execute(query, {"playlist_id": playlist_id})
    return result.scalar()


def _remove_old_collaborative_playlists(db_conn, creator_id: int, created_for_id: int, source_patch: str):
    """
       Remove all the collaborative playlists for the given creator, credit_for and source_patch.
       This function will be used in the create function in order to remove the old collaborative playlists
       that the new playlist replaces, all in one transaction.
    """
    del_query = text("""
        DELETE FROM playlist.playlist
              WHERE creator_id = :creator_id
                AND additional_metadata->'algorithm_metadata'->>'source_patch' = :source_patch
                AND created_for_id = :created_for_id
    """)
    db_conn.execute(del_query, {
        "creator_id": creator_id,
        "created_for_id": created_for_id,
        "source_patch": source_patch
    })


def create(db_conn, playlist: model_playlist.WritablePlaylist) -> model_playlist.Playlist:
    """Create a playlist

    Arguments:
        db_conn: database connection
        playlist: A playlist to add

    Raises:
        InvalidUser: if ``playlist.creator_id`` isn't a valid listenbrainz user id,
          or if ``playlist.created_for_id`` is set and isn't a valid listenbrainz user id

    Returns:
        a Playlist, representing the playlist that was inserted, with the id, mbid, and created date added.

    """
    # TODO: These two gets should be done in a single query
    creator = db_user.get(db_conn, playlist.creator_id)
    if creator is None:
        raise InvalidUser("Invalid creator user ID")

    # TODO: In a way this is less than ideal -- the caller must take the string name and find the ID,
    # and then the name is fetched for verification again. Should we accept created_for here and do
    # lookup only here and not he in the API call validation?
    if playlist.created_for_id:
        created_for = db_user.get(db_conn, playlist.created_for_id)
        if created_for is None:
            raise InvalidUser("Invalid created_for user ID")

    query = text("""
        INSERT INTO playlist.playlist (creator_id
                                     , name
                                     , description
                                     , public
                                     , copied_from_id
                                     , created_for_id
                                     , additional_metadata)
                               VALUES (:creator_id
                                     , :name
                                     , :description
                                     , :public
                                     , :copied_from_id
                                     , :created_for_id
                                     , :additional_metadata)
                             RETURNING id, mbid, created
    """)
    fields = playlist.dict(include={'creator_id', 'name', 'description', 'public',
                                    'copied_from_id', 'created_for_id'})
    fields["additional_metadata"] = _metadata_for_db(playlist.additional_metadata)

    # This code seems out of place for a create function, but in order to keep the deletion of
    # old collaborative playlists in the same transaction as creating new playlists, it needs to
    # to be here.
    if playlist.creator_id in (LISTENBRAINZ_USER_ID, TROI_BOT_USER_ID) and playlist.created_for_id is not None and \
            playlist.additional_metadata is not None and "algorithm_metadata" in playlist.additional_metadata\
            and "source_patch" in playlist.additional_metadata["algorithm_metadata"]:
        _remove_old_collaborative_playlists(
            db_conn,
            playlist.creator_id,
            playlist.created_for_id,
            playlist.additional_metadata["algorithm_metadata"]["source_patch"]
        )

    result = db_conn.execute(query, fields)
    row = result.fetchone()
    playlist.id = row.id
    playlist.mbid = row.mbid
    playlist.created = row.created
    playlist.creator = creator["musicbrainz_id"]
    playlist.recordings = insert_recordings(db_conn, playlist.id, playlist.recordings, 0)

    if playlist.collaborator_ids:
        add_playlist_collaborators(db_conn, playlist.id, playlist.collaborator_ids)
        collaborator_ids = get_collaborators_for_playlists(db_conn, [playlist.id])
        collaborator_ids = collaborator_ids.get(playlist.id, [])
        playlist.collaborators = get_collaborators_names_from_ids(db_conn, collaborator_ids)

    db_conn.commit()

    return model_playlist.Playlist.parse_obj(playlist.dict())


def add_playlist_collaborators(db_conn, playlist_id, collaborator_ids):
    delete_query = text("""
        DELETE FROM playlist.playlist_collaborator
              WHERE playlist_id = :playlist_id
    """)
    insert_query = sqlalchemy.text("""
        INSERT INTO playlist.playlist_collaborator (playlist_id, collaborator_id)
                VALUES (:playlist_id, :collaborator_id)
    """)

    collaborator_params = [{"playlist_id": playlist_id, "collaborator_id": c_id} for c_id in collaborator_ids]
    db_conn.execute(delete_query, {"playlist_id": playlist_id})
    if collaborator_params:
        db_conn.execute(insert_query, collaborator_params)


def get_collaborators_names_from_ids(db_conn, collaborator_ids: List[int]):
    if not collaborator_ids:
        return []

    query = text("""
        SELECT musicbrainz_id
          FROM "user"
         WHERE id IN :collaborator_ids
    """)
    result = db_conn.execute(query, {"collaborator_ids": tuple(collaborator_ids)})
    collaborators = [row[0] for row in result.fetchall()]
    collaborators.sort()
    return collaborators


def update_playlist(db_conn, playlist: model_playlist.Playlist):
    """Update playlist metadata (Name, description, public flag)

    Arguments:

    """

    query = text("""
        UPDATE playlist.playlist
           SET name = :name
             , description = :description
             , public = :public
             , additional_metadata = :additional_metadata
         WHERE id = :id
    """)
    params = {
        'id': playlist.id,
        'name': playlist.name,
        'description': playlist.description,
        'public': playlist.public,
        'additional_metadata': _metadata_for_db(playlist.additional_metadata)
    }
    db_conn.execute(query, params)
    # Unconditionally add collaborators, this allows us to delete all collaborators
    # if [] is passed in.
    # TODO: Optimise this by getting collaborators from the database and only updating
    #  if what has passed is different to what exists
    add_playlist_collaborators(db_conn, playlist.id, playlist.collaborator_ids)
    collaborator_ids = get_collaborators_for_playlists(db_conn, [playlist.id])
    collaborator_ids = collaborator_ids.get(playlist.id, [])
    playlist.collaborators = get_collaborators_names_from_ids(db_conn, playlist.collaborator_ids)
    playlist.last_updated = set_last_updated(db_conn, playlist.id)
    db_conn.commit()
    return playlist


def set_last_updated(db_conn, playlist_id):
    query = text("""
        UPDATE playlist.playlist
           SET last_updated = now()
         WHERE id = :playlist_id
     RETURNING last_updated""")
    result = db_conn.execute(query, {"playlist_id": playlist_id})
    return result.fetchone()[0]


def copy_playlist(db_conn, playlist: model_playlist.Playlist, creator_id: int):
    newplaylist = playlist.copy()
    newplaylist.name = "Copy of " + newplaylist.name
    newplaylist.creator_id = creator_id
    newplaylist.copied_from_id = playlist.id
    newplaylist.created_for_id = None
    newplaylist.created_for = None
    newplaylist.collaborator_ids = []
    newplaylist.collaborators = []
    # TODO: We need a copied_from_mbid (calculated) field in the playlist object so we can show the mbid in the ui

    copied = create(db_conn, newplaylist)
    if playlist.tags:
        add_tags_to_playlist(db_conn, copied.id, playlist.tags)
    return copied


def delete_playlist(db_conn, playlist: model_playlist.Playlist):
    """Delete a playlist.

    Arguments:
        db_conn: database connection
        playlist: The playlist to delete

    Returns:
        True if the playlist was deleted, False if no such playlist with the given mbid exists
    """
    return delete_playlist_by_mbid(db_conn, playlist.mbid)


def delete_playlist_by_mbid(db_conn, playlist_mbid: str):
    """Delete a playlist given an mbid.

    Arguments:
        db_conn: database connection
        playlist_mbid: The mbid of the playlist to delete

    Returns:
        True if the playlist was deleted, False if no such playlist with the given mbid exists
    """
    query = text("""
        DELETE FROM playlist.playlist
              WHERE playlist.mbid = :playlist_mbid
    """)
    result = db_conn.execute(query, {"playlist_mbid": playlist_mbid})
    db_conn.commit()
    return result.rowcount == 1


def insert_recordings(db_conn, playlist_id: int, recordings: List[model_playlist.WritablePlaylistRecording],
                      starting_position: int):
    """Insert recordings to an existing playlist. The position field will be computed based on the order
    of the provided recordings.

    Arguments:
        db_conn: database connection
        playlist_id: the playlist id to add the recordings to
        recordings: a list of recordings to add
        starting_position: The position number to set in the first recording. The first recording in a playlist is position 0
    """
    if not recordings:
        return []

    insert_ts = datetime.datetime.now(tz=datetime.timezone.utc)
    for position, recording in enumerate(recordings, starting_position):
        recording.playlist_id = playlist_id
        recording.position = position
        if not recording.created:
            recording.created = insert_ts

    query = text("""
        INSERT INTO playlist.playlist_recording (playlist_id, position, mbid, added_by_id, created)
             SELECT *
               FROM unnest(
                        :playlist_ids,
                        :positions,
                        CAST(:mbids AS uuid[]),
                        :added_by_ids,
                        :created_times
                    )
          RETURNING id, position
    """)

    playlist_ids, positions, mbids, added_by_ids, created_times = map(
        list,
        zip(*(
            (r.playlist_id, r.position, str(r.mbid), r.added_by_id, r.created)
            for r in recordings
        )),
    )
    result = db_conn.execute(query, {
        'playlist_ids': playlist_ids,
        'positions': positions,
        'mbids': mbids,
        'added_by_ids': added_by_ids,
        'created_times': created_times,
    })
    id_by_position = {row.position: row.id for row in result.fetchall()}

    unique_user_ids = list({r.added_by_id for r in recordings})
    user_id_map = db_user.get_users_by_id(db_conn, unique_user_ids)

    return_recordings = []
    for recording in recordings:
        recording.id = id_by_position[recording.position]
        recording.added_by = user_id_map.get(recording.added_by_id)
        return_recordings.append(model_playlist.PlaylistRecording.parse_obj(recording.dict()))
    return return_recordings


def delete_recordings_from_playlist(db_conn, playlist: model_playlist.Playlist, remove_from: int, remove_count: int):
    """Delete recordings from a playlist. If the remove_from + remove_count is more than the number
    of items in the playlist, silently remove as many as possible

    Arguments:
        db_conn: database connection
        playlist: The playlist to remove recordings from
        remove_from: The position to remove from, 0 indexed
        remove_count: The number of items to remove

    Raises:
        ValueError: if ``remove_from`` is less than 0, or greater than the number of recordings in the playlist
        ValueError: if ``remove_count`` is less than or equal to 0

    """
    # If recordings are at the end of the list, just remove them

    # If in the middle, find where they are:
    #   [existing] | [to-remove] | [trailing]
    # Items in trailing need to be renumbered starting from

    # If at the beginning, this is a special case of in the middle
    # TODO: these queries assume that the the passed in playlist is up to date, it should verify
    #   in case it's changed

    if remove_count < 1:
        raise ValueError("Need to ask to remove at least one recording")
    if remove_from < 0:
        raise ValueError("Cannot remove from negative index")
    if remove_from >= len(playlist.recordings):
        raise ValueError("Cannot remove item past the end of the list of recordings")

    delete = text("""
        DELETE FROM playlist.playlist_recording
          WHERE playlist_id = :playlist_id
            AND position >= :position_start
            AND position < :position_end
    """)
    reorder = text("""
        UPDATE playlist.playlist_recording
           SET position = position + :offset
         WHERE playlist_id = :playlist_id
           AND position >= :position
    """)
    delete_params = {"playlist_id": playlist.id,
                     "position_start": remove_from,
                     "position_end": remove_from+remove_count}
    db_conn.execute(delete, delete_params)
    if remove_from + remove_count < len(playlist.recordings):
        reorder_params = {"playlist_id": playlist.id,
                          "position": remove_from + remove_count,
                          "offset": -1 * remove_count}
        db_conn.execute(reorder, reorder_params)
    # TODO: In move_recordings we call delete and then add, so this is called twice
    set_last_updated(db_conn, playlist.id)
    db_conn.commit()


def add_recordings_to_playlist(db_conn, playlist: model_playlist.Playlist,
                               recordings: List[model_playlist.WritablePlaylistRecording], position: int = None):
    """Add some recordings to a playlist at a given position

    Recording positions are counted from 0, and recordings are added at the given position. If the playlist
    has other recordings at this position, they will be moved

    Arguments:
        db_conn: database connection
        playlist: A Playlist to append to. Must be loaded with ``get_by_id`` and have and id and recordings set
        recordings: A list of recordings to add
        position: The position in the existing playlist after which to add the recordings. If ``None`` or
           the position is greater than the number of recordings currently in the playlist, append them.

    Returns:
        The provided playlist with the recordings added
    """

    # TODO: Need to check if there are actually recordings in this playlist that aren't declared
    #   - can we just check if there's an exception on insert?
    # TODO: Need unique key on (playlist_id, position) on playlist_recording
    # TODO: This is the same reorder method as delete
    reorder = text("""
        UPDATE playlist.playlist_recording
           SET position = position + :offset
         WHERE playlist_id = :playlist_id
           AND position >= :position
    """)
    if position is None:
        position = len(playlist.recordings)

    if position < len(playlist.recordings):
        reorder_params = {"playlist_id": playlist.id,
                          "offset": len(recordings),
                          "position": position}
        db_conn.execute(reorder, reorder_params)
    recordings = insert_recordings(db_conn, playlist.id, recordings, position)
    playlist.recordings = playlist.recordings[0:position] + recordings + playlist.recordings[position:]
    set_last_updated(db_conn, playlist.id)
    db_conn.commit()
    return playlist


def move_recordings(db_conn, playlist: model_playlist.Playlist, position_from: int, position_to: int, count: int):
    # TODO: This must be done in a single transaction
    removed = playlist.recordings[position_from:position_from+count]
    delete_recordings_from_playlist(db_conn, playlist, position_from, count)
    add_recordings_to_playlist(db_conn, playlist, removed, position_to)


def replace_recordings_in_playlist(db_conn, playlist: model_playlist.Playlist,
                                   recordings: List[model_playlist.WritablePlaylistRecording]):
    """Replace all the recordings in a playlist with the given recordings, in their given order.

    The old recordings are deleted and the new ones inserted in the same transaction, so the
    playlist is never left partly replaced. An empty list removes all the recordings.

    Arguments:
        db_conn: database connection
        playlist: The playlist to replace the recordings of. It only needs to have an id.
        recordings: The new recordings for the playlist

    Returns:
        The provided playlist with its recordings set to the new ones
    """
    delete = text("""
        DELETE FROM playlist.playlist_recording
              WHERE playlist_id = :playlist_id
    """)
    db_conn.execute(delete, {"playlist_id": playlist.id})
    playlist.recordings = insert_recordings(db_conn, playlist.id, recordings, 0)
    set_last_updated(db_conn, playlist.id)
    db_conn.commit()
    return playlist


def get_playlist_recordings_metadata(mb_curs, listens_curs, playlist: Playlist) -> Playlist:
    """ Retrieve metadata for all recordings in a playlist from the database. """
    mbids = [str(item.mbid) for item in playlist.recordings]
    if not mbids:
        return playlist

    rows = load_recordings_from_mbids_with_redirects(mb_curs, listens_curs, mbids)

    for rec, row in zip(playlist.recordings, rows):
        rec.artist_credit = row.get("artist_credit_name", "")
        if "artist_credit_mbids" in row and row["artist_credit_mbids"] is not None:
            rec.artist_mbids = [UUID(mbid) for mbid in row["artist_credit_mbids"]]
        rec.title = row.get("recording_name", "")
        rec.release_name = row.get("release_name", "")
        rec.duration_ms = row.get("length", "")

        caa_id = row.get("caa_id")
        caa_release_mbid = row.get("caa_release_mbid")
        additional_metadata = {}
        if caa_id and caa_release_mbid:
            additional_metadata["caa_id"] = caa_id
            additional_metadata["caa_release_mbid"] = caa_release_mbid

        if row.get("artists"):
            additional_metadata["artists"] = row["artists"]

        if additional_metadata:
            rec.additional_metadata = additional_metadata

    return playlist


def get_playlist_count(db_conn, creator_ids: List[str]) -> dict:
    query = text("""
        SELECT creator_id, COUNT(*) as count
          FROM playlist.playlist
         WHERE creator_id IN :creator_ids
      GROUP BY creator_id
    """)
    result = db_conn.execute(query, {"creator_ids": tuple(creator_ids)})
    return {row[0]: row[1] for row in result.fetchall()}


def delete_playlists_by_user_id(db_conn, user_id: int) -> int:
    """Delete all playlists for a given user.

    This deletes playlists where the user is the creator (creator_id = user_id)
    or where the playlist was created for the user (created_for_id = user_id).
    It also removes the user from playlist collaborators. The caller is responsible
    for committing, so that the deletion can be part of a larger transaction.

    Arguments:
        db_conn: database connection
        user_id: The user id to delete playlists for
    """
    delete_collaborators_query = text("""
        DELETE FROM playlist.playlist_collaborator
              WHERE collaborator_id = :user_id
    """)
    db_conn.execute(delete_collaborators_query, {"user_id": user_id})

    delete_playlist_query = text("""
        DELETE FROM playlist.playlist
              WHERE creator_id = :user_id
                 OR created_for_id = :user_id
    """)
    db_conn.execute(delete_playlist_query, {"user_id": user_id})
