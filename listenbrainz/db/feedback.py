import sqlalchemy
from sqlalchemy import text

from listenbrainz import db
from listenbrainz.db.msid_mbid_mapping import fetch_track_metadata_for_items
from listenbrainz.db.model.feedback import Feedback
from typing import List

from psycopg2.extras import execute_values
from psycopg2.sql import SQL, Identifier

INSERT_QUERIES = {
    "msid": """
        INSERT INTO recording_feedback (user_id, recording_msid, score)
             VALUES (:user_id, :recording_msid, :score)
    """,
    "mbid": """
        INSERT INTO recording_feedback (user_id, recording_mbid, score)
             VALUES (:user_id, :recording_mbid, :score)
    """,
    "both": """
        INSERT INTO recording_feedback (user_id, recording_mbid, recording_msid, score)
             VALUES (:user_id, :recording_mbid, :recording_msid, :score)
    """
}

DELETE_QUERIES = {
    "msid": "DELETE FROM recording_feedback WHERE user_id = :user_id AND recording_msid = :recording_msid",
    "mbid": "DELETE FROM recording_feedback WHERE user_id = :user_id AND recording_mbid = :recording_mbid",
    "both": """
        DELETE FROM recording_feedback
              WHERE user_id = :user_id
                AND (
                    recording_msid = :recording_msid
                 OR recording_mbid = :recording_mbid
                    )
    """
}


def insert(db_conn, feedback: Feedback, listens_conn=None):
    """ Inserts a feedback record for a user's loved/hated recording into the database.
        If the record is already present for the user, the score is updated to the new
        value passed.

        Args:
            db_conn: database connection
            feedback: An object of class Feedback
    """

    params = {
        'user_id': feedback.user_id,
        'score': feedback.score,
    }

    if feedback.recording_msid is not None and feedback.recording_mbid is not None:
        # both recording_msid and recording_mbid available
        params['recording_msid'] = feedback.recording_msid
        params['recording_mbid'] = feedback.recording_mbid
        delete_query = DELETE_QUERIES["both"]
        insert_query = INSERT_QUERIES["both"]
    elif feedback.recording_mbid is not None:  # only recording_mbid available
        params['recording_mbid'] = feedback.recording_mbid
        delete_query = DELETE_QUERIES["mbid"]
        insert_query = INSERT_QUERIES["mbid"]
    else:  # only recording_msid available
        params['recording_msid'] = feedback.recording_msid
        delete_query = DELETE_QUERIES["msid"]
        insert_query = INSERT_QUERIES["msid"]

    # delete the existing feedback and then insert new feedback. we cannot use ON CONFLICT DO UPDATE
    # because it is possible for a user to submit the feedback using recording_msid only and then using
    # both recording_msid and recording_mbid at once in which case the ON CONFLICT doesn't work well.
    _delete_feedback_aliases(db_conn, listens_conn, feedback, delete_query, params)
    db_conn.execute(text(insert_query), params)
    db_conn.commit()


def delete(db_conn, feedback: Feedback, listens_conn=None):
    """ Deletes the feedback record for a given recording for the user from the database

        Args:
            db_conn: database connection
            feedback: An object of class Feedback
    """
    params = {"user_id": feedback.user_id}

    if feedback.recording_msid is not None and feedback.recording_mbid is not None:
        # both recording_msid and recording_mbid available
        params['recording_msid'] = feedback.recording_msid
        params['recording_mbid'] = feedback.recording_mbid
        query = DELETE_QUERIES["both"]
    elif feedback.recording_mbid is not None:  # only recording_mbid available
        params['recording_mbid'] = feedback.recording_mbid
        query = DELETE_QUERIES["mbid"]
    else:  # only recording_msid available
        params['recording_msid'] = feedback.recording_msid
        query = DELETE_QUERIES["msid"]

    _delete_feedback_aliases(db_conn, listens_conn, feedback, query, params)
    db_conn.commit()


def get_feedback_for_user(db_conn, listens_conn, user_id: int, limit: int, offset: int,
                          score: int = None, metadata: bool = False) -> List[Feedback]:
    """ Get a list of recording feedback given by the user in descending order of their creation

        Args:
            db_conn: database connection
            listens_conn: listens database connection
            user_id: the row ID of the user in the DB
            score: the score value by which the results are to be filtered. If 1 then returns the loved recordings,
                   if -1 returns hated recordings.
            limit: number of rows to be returned
            offset: number of feedback to skip from the beginning
            metadata: fetch metadata for the returned feedback recordings

        Returns:
            A list of Feedback objects
    """

    args = {"user_id": user_id, "limit": limit, "offset": offset}
    query = """ SELECT user_id
                     , "user".musicbrainz_id AS user_name
                     , recording_msid::text
                     , recording_mbid::text
                     , score
                     , recording_feedback.created
                  FROM recording_feedback
                  JOIN "user"
                    ON "user".id = recording_feedback.user_id
                 WHERE user_id = :user_id
    """

    if score:
        query += " AND score = :score"
        args["score"] = score

    query += """ ORDER BY recording_feedback.created DESC
                 LIMIT :limit OFFSET :offset """

    result = db_conn.execute(sqlalchemy.text(query), args)
    feedback = [Feedback(**row) for row in result.mappings()]

    if metadata and len(feedback) > 0:
        feedback = fetch_track_metadata_for_items(listens_conn, feedback)

    return feedback


def get_feedback_count_for_user(db_conn, user_id: int, score=None) -> int:
    """ Get total number of recording feedback given by the user

        Args:
            db_conn: database connection
            user_id: the row ID of the user in the DB
            score: If 1, fetch count for all the loved feedback,
                   if -1 fetch count for all the hated feedback,
                   if None, fetch count for all feedback

        Returns:
            The total number of recording feedback given by the user
    """

    query = "SELECT count(*) AS value FROM recording_feedback WHERE user_id = :user_id"
    args = {'user_id': user_id}

    if score is not None:
        query += " AND score = :score"
        args['score'] = score

    result = db_conn.execute(text(query), args)
    count = int(result.fetchone().value)

    return count


def get_feedback_for_recording(db_conn, recording_type: str, recording: str, limit: int,
                               offset: int, score: int = None) -> List[Feedback]:
    """ Get a list of recording feedback for a given recording in descending order of their creation

        Args:
            db_conn: database connection
            recording_type: type of id, recording_msid or recording_mbid
            recording: the msid or mbid of the recording
            score: the score value by which the results are to be filtered. If 1 then returns the loved recordings,
                   if -1 returns hated recordings.
            limit: number of rows to be returned
            offset: number of feedback to skip from the beginning

        Returns:
            A list of Feedback objects
    """

    args = {"recording": recording, "limit": limit, "offset": offset}
    query = """
        SELECT user_id
             , "user".musicbrainz_id AS user_name
             , recording_msid::text
             , recording_mbid::text
             , score
             , recording_feedback.created
          FROM recording_feedback
          JOIN "user"
            ON "user".id = recording_feedback.user_id
         WHERE """ + recording_type + " = :recording"

    if score:
        query += " AND score = :score"
        args["score"] = score

    query += """ ORDER BY recording_feedback.created DESC
                 LIMIT :limit OFFSET :offset """

    result = db_conn.execute(text(query), args)
    return [Feedback(**row) for row in result.mappings()]


def get_feedback_count_for_recording(db_conn, recording_type: str, recording: str) -> int:
    """ Get total number of recording feedback for a given recording

        Args:
            db_conn: database connection
            recording_type: type of id, recording_msid or recording_mbid
            recording: the ID of the recording

        Returns:
            The total number of recording feedback for a given recording
    """
    query = "SELECT count(*) AS value FROM recording_feedback WHERE " + recording_type + " = :recording"
    result = db_conn.execute(text(query), {"recording": recording})
    count = int(result.fetchone().value)
    return count



def _delete_feedback_aliases(db_conn, listens_conn, feedback, query, params):
    """Remove feedback for all merged recording IDs, scoped to this user."""
    if listens_conn is None or feedback.recording_mbid is None:
        db_conn.execute(text(query), params)
        return

    aliases = _feedback_recording_aliases(listens_conn, [feedback.recording_mbid])
    db_conn.execute(text("""
        DELETE FROM recording_feedback
         WHERE user_id = :user_id
           AND (recording_mbid = ANY(CAST(:mbids AS uuid[]))
                OR recording_msid = CAST(:msid AS uuid))
    """), {"user_id": feedback.user_id,
           "mbids": sorted(aliases[feedback.recording_mbid]),
           "msid": feedback.recording_msid})


def _feedback_recording_aliases(listens_conn, recording_mbids):
    """Return requested MBIDs and all aliases of their canonical recordings."""
    if not recording_mbids:
        return {}
    rows = listens_conn.execute(text("""
        WITH requested AS (
            SELECT DISTINCT mbid
              FROM unnest(CAST(:mbids AS uuid[])) AS ids(mbid)
        ), canonical AS (
            SELECT requested.mbid, COALESCE(r.new_mbid, requested.mbid) AS canonical_mbid
              FROM requested
              LEFT JOIN mapping.recording_mbid_redirect r ON r.old_mbid = requested.mbid
        )
        SELECT mbid::text AS requested, canonical_mbid::text AS alias FROM canonical
        UNION
        SELECT c.mbid::text, r.old_mbid::text
          FROM canonical c
          JOIN mapping.recording_mbid_redirect r ON r.new_mbid = c.canonical_mbid
    """), {"mbids": recording_mbids})
    aliases = {mbid: {mbid} for mbid in recording_mbids}
    for row in rows:
        aliases.setdefault(row.requested, set()).add(row.alias)
    return aliases


def get_feedback_for_multiple_recordings_for_user(db_conn, user_id: int, user_name: str, recording_msids: List[str],
                                                  recording_mbids: List[str], listens_conn=None) -> List[Feedback]:
    """ Get a list of recording feedback given by the user for given recordings

        For each recording msid and recording mbid,
            - if record is present then return it
            - if record is not present then return a pseudo record with score = 0

        Args:
            db_conn: database connection
            user_id: the row ID of the user in the DB
            user_name: the user name of the user, not used in the query but only for creating the
                response to be returned from the api
            recording_msids: list of recording_msid for which feedback records are to be obtained
            recording_mbids: list of recording_mbid for which feedback records are to be obtained

        Returns:
            A list of Feedback objects
    """
    # Fetch aliases only when a listens connection is supplied. The feedback
    # table is in a separate database, so resolve redirects in a batch first.
    if listens_conn is not None and recording_mbids:
        # Validate before PostgreSQL casts the IDs, preserving API 400 responses.
        recording_mbids = [Feedback(user_id=user_id, recording_mbid=mbid, score=0).recording_mbid
                           for mbid in recording_mbids]
        aliases = _feedback_recording_aliases(listens_conn, recording_mbids)
        if any(len(group) > 1 for group in aliases.values()):
            all_mbids = sorted(set().union(*aliases.values()))
            rows = list(db_conn.execute(text("""
                SELECT recording_mbid::text AS recording_mbid,
                       recording_msid::text AS recording_msid, score
                  FROM recording_feedback
                 WHERE user_id = :user_id
                   AND recording_mbid = ANY(CAST(:mbids AS uuid[]))
                 ORDER BY created DESC, id DESC
            """), {"user_id": user_id, "mbids": all_mbids}))
            # Choose the most recent feedback across a merge group consistently.
            by_mbid = {}
            for rank, row in enumerate(rows):
                by_mbid.setdefault(row.recording_mbid, (rank, row))
            feedback = []
            for mbid in dict.fromkeys(recording_mbids):
                candidates = [by_mbid[a] for a in aliases[mbid] if a in by_mbid]
                row = min(candidates, key=lambda candidate: candidate[0])[1] if candidates else None
                feedback.append(Feedback(user_id=user_id, user_name=user_name,
                                         recording_mbid=mbid,
                                         recording_msid=row.recording_msid if row else None,
                                         score=row.score if row else 0))
            if recording_msids:
                msid_feedback = get_feedback_for_multiple_recordings_for_user(
                    db_conn, user_id, user_name, recording_msids, [])
                for fb in msid_feedback:
                    if fb.recording_msid in {item.recording_msid for item in feedback}:
                        continue
                    if fb.recording_mbid in all_mbids:
                        # Avoid overwriting the resolved MBID score in the client.
                        fb.recording_mbid = None
                    if fb not in feedback:
                        feedback.append(fb)
            return feedback

    params = {
        "user_id": user_id
    }

    query_base = """
            WITH rf AS (
              SELECT user_id, recording_msid::text, recording_mbid::text, score
                FROM recording_feedback
               WHERE recording_feedback.user_id = :user_id
            )
    """

    query_msid = """
              SELECT recording_msid
                   , recording_mbid
                   , COALESCE(rf.score, 0) AS score
                FROM UNNEST(:recording_msids) recording_msid
     LEFT OUTER JOIN rf
               USING (recording_msid)
    """

    query_mbid = """
              SELECT recording_msid
                   , recording_mbid
                   , COALESCE(rf.score, 0) AS score
                FROM UNNEST(:recording_mbids) recording_mbid
     LEFT OUTER JOIN rf
               USING (recording_mbid)
    """

    # we cannot use single query here because recordings parameter passed to UNNEST should
    # not be empty so that we check which list is not empty and construct the query accordingly
    if recording_msids and recording_mbids:  # both msid and mbid list are not empty
        params["recording_msids"] = recording_msids
        params["recording_mbids"] = recording_mbids
        query_remaining = query_msid + " UNION " + query_mbid
    elif recording_msids:  # only msid list is not empty
        params["recording_msids"] = recording_msids
        query_remaining = query_msid
    else:  # only mbid list is not empty
        params["recording_mbids"] = recording_mbids
        query_remaining = query_mbid

    query = query_base + query_remaining
    result = db_conn.execute(text(query), params)
    return [Feedback(user_id=user_id, user_name=user_name, **row) for row in result.mappings()]


def bulk_insert_loved_tracks(db_conn, user_id: int, feedback: list[tuple[int, str]], column: str = 'recording_mbid'):
    """ Insert loved tracks imported from external services into feedback table """
    # delete existing feedback for given mbids and then import new in same transaction
    delete_query = SQL("""
               WITH entries(user_id, {column}) AS (VALUES %s)
        DELETE FROM recording_feedback rf
              USING entries e
              WHERE e.user_id = rf.user_id
                AND e.{column}::uuid = rf.{column}
    """).format(column=Identifier(column))
    insert_query = SQL("""
        INSERT INTO recording_feedback (user_id, created, {column}, score)
             VALUES %s
    """).format(column=Identifier(column))
    
    with db_conn.connection.cursor() as cursor:
        if feedback:
            execute_values(cursor, delete_query, [(mbid,) for ts, mbid in feedback], template=f"({user_id}, %s)")
            execute_values(cursor, insert_query, feedback, template=f"({user_id}, to_timestamp(%s), %s, 1)")
    
    db_conn.connection.commit()
