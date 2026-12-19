# listenbrainz-server - Server for the ListenBrainz project.
#
# Copyright (C) 2026 MetaBrainz Foundation Inc.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

import logging
from contextlib import contextmanager
from typing import Any, Dict, List, Optional
import sqlalchemy

logger = logging.getLogger(__name__)


@contextmanager
def _transaction(db_conn):
    """Context manager for atomic database operations.

    Supports both standalone connections and pre-existing transactions
    via nested savepoints.
    """
    if db_conn.in_transaction():
        with db_conn.begin_nested():
            yield
        db_conn.commit()
    else:
        with db_conn.begin():
            yield


def register_run(db_conn, run_id: str, entity_type: str, stats_range: str, total_records: Optional[int] = None) -> int:
    """Register a new calculation run and assign a monotonically increasing generation number.

    Serializes concurrent registrations for the same (entity_type, stats_range)
    using row-level locking on excessive_listens_state.

    Args:
        db_conn: SQLAlchemy database connection.
        run_id: Unique UUID string for the calculation run.
        entity_type: Entity type ('artists', 'recordings', 'releases', 'release_groups').
        stats_range: Statistics range (e.g. 'all_time', 'week', etc.).
        total_records: Optional total expected record count declared by Spark.

    Returns:
        The generation number assigned to this run.
    """
    with _transaction(db_conn):
        # 1. Ensure the state row exists
        db_conn.execute(sqlalchemy.text("""
            INSERT INTO excessive_listens_state (
                entity_type, stats_range, latest_generation, published_generation
            ) VALUES (
                :entity_type, :stats_range, 0, 0
            )
            ON CONFLICT (entity_type, stats_range) DO NOTHING
        """), {
            "entity_type": entity_type,
            "stats_range": stats_range
        })

        # 2. Lock the state row exclusively to serialize generation allocation
        state = db_conn.execute(sqlalchemy.text("""
            SELECT latest_generation, published_generation
              FROM excessive_listens_state
             WHERE entity_type = :entity_type
               AND stats_range = :stats_range
               FOR UPDATE
        """), {
            "entity_type": entity_type,
            "stats_range": stats_range
        }).mappings().one()

        # 3. Check for duplicate start message (idempotency)
        existing_run = db_conn.execute(sqlalchemy.text("""
            SELECT generation, status
              FROM excessive_listens_runs
             WHERE run_id = :run_id
               FOR UPDATE
        """), {
            "run_id": run_id
        }).mappings().first()

        if existing_run:
            logger.info("Run %s already registered with generation %d", run_id, existing_run["generation"])
            return existing_run["generation"]

        # 4. Allocate next monotonic generation
        new_generation = state["latest_generation"] + 1

        db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_state
               SET latest_generation = :new_generation
             WHERE entity_type = :entity_type
               AND stats_range = :stats_range
        """), {
            "new_generation": new_generation,
            "entity_type": entity_type,
            "stats_range": stats_range
        })

        # 5. Insert run record
        db_conn.execute(sqlalchemy.text("""
            INSERT INTO excessive_listens_runs (
                run_id, entity_type, stats_range, generation, status, total_records, created_at
            ) VALUES (
                :run_id, :entity_type, :stats_range, :generation, 'in_progress', :total_records, NOW()
            )
        """), {
            "run_id": run_id,
            "entity_type": entity_type,
            "stats_range": stats_range,
            "generation": new_generation,
            "total_records": total_records
        })

        logger.info("Registered run %s for %s:%s with generation %d", run_id, entity_type, stats_range, new_generation)
        return new_generation


def stage_chunks(db_conn, run_id: str, records: List[Dict[str, Any]]) -> bool:
    """Insert a chunk of excessive listens records into the staging table.

    Validates that the target run is still in_progress before writing.
    Duplicate records within a chunk or redelivered chunks are ignored via ON CONFLICT DO NOTHING.

    Args:
        db_conn: SQLAlchemy database connection.
        run_id: Unique UUID string for the calculation run.
        records: List of dictionaries representing excessive listen records.

    Returns:
        True if records were processed, False if run is inactive/superseded.
    """
    if not records:
        return True

    with _transaction(db_conn):
        status = db_conn.execute(sqlalchemy.text("""
            SELECT status
              FROM excessive_listens_runs
             WHERE run_id = :run_id
               FOR UPDATE
        """), {"run_id": run_id}).scalar()

        if status != "in_progress":
            logger.warning("Discarding %d chunk records for inactive run %s (status: %s)", len(records), run_id, status)
            return False

        # Prepare parameters
        for record in records:
            db_conn.execute(sqlalchemy.text("""
                INSERT INTO excessive_listens_staging (
                    run_id, user_id, entity_type, stats_range, entity_key,
                    entity_name, entity_mbid, artist_name, release_name,
                    listen_count, threshold
                ) VALUES (
                    :run_id, :user_id, :entity_type, :stats_range, :entity_key,
                    :entity_name, :entity_mbid, :artist_name, :release_name,
                    :listen_count, :threshold
                )
                ON CONFLICT (run_id, user_id, entity_type, stats_range, entity_key) DO NOTHING
            """), {
                "run_id": run_id,
                "user_id": record["user_id"],
                "entity_type": record["entity_type"],
                "stats_range": record["stats_range"],
                "entity_key": record["entity_key"],
                "entity_name": record["entity_name"],
                "entity_mbid": record.get("entity_mbid"),
                "artist_name": record.get("artist_name"),
                "release_name": record.get("release_name"),
                "listen_count": record["listen_count"],
                "threshold": record.get("threshold", 500)
            })

    return True


def finalize_run(db_conn, run_id: str, entity_type: str, stats_range: str, total_records: int) -> Dict[str, Any]:
    """Finalize a calculation run using Policy A: Latest-Started-Run-Wins.

    A run may publish if and only if run.generation == state.latest_generation.
    If a newer run has already started, this run is marked superseded and its staging records are purged.
    All statements are executed separately within an atomic transaction.

    Args:
        db_conn: SQLAlchemy database connection.
        run_id: Unique UUID string for the calculation run.
        entity_type: Entity type ('artists', 'recordings', 'releases', 'release_groups').
        stats_range: Statistics range (e.g. 'all_time', 'week', etc.).
        total_records: Declared total record count that should be in staging.

    Returns:
        Dict with 'status' ('published', 'superseded', 'failed') and details.
    """
    with _transaction(db_conn):
        # 1. Lock the slice state row exclusively
        state = db_conn.execute(sqlalchemy.text("""
            SELECT latest_generation, published_generation
              FROM excessive_listens_state
             WHERE entity_type = :entity_type
               AND stats_range = :stats_range
               FOR UPDATE
        """), {
            "entity_type": entity_type,
            "stats_range": stats_range
        }).mappings().one_or_none()

        if state is None:
            run_slice = db_conn.execute(sqlalchemy.text("""
                SELECT entity_type, stats_range
                  FROM excessive_listens_runs
                 WHERE run_id = :run_id
            """), {
                "run_id": run_id
            }).mappings().one_or_none()
            if run_slice is not None and (
                run_slice["entity_type"] != entity_type or run_slice["stats_range"] != stats_range
            ):
                logger.error(
                    "Run %s slice mismatch during finalization: run belongs to %s:%s, got %s:%s",
                    run_id, run_slice["entity_type"], run_slice["stats_range"], entity_type, stats_range
                )
                return {
                    "status": "failed",
                    "reason": "slice_mismatch",
                    "expected_entity_type": run_slice["entity_type"],
                    "expected_stats_range": run_slice["stats_range"],
                    "entity_type": entity_type,
                    "stats_range": stats_range,
                }
            logger.error("State record missing for %s:%s during finalization of run %s", entity_type, stats_range, run_id)
            return {"status": "failed", "reason": "missing_state"}

        # 2. Lock the run row exclusively
        run = db_conn.execute(sqlalchemy.text("""
            SELECT entity_type, stats_range, generation, status, total_records
              FROM excessive_listens_runs
             WHERE run_id = :run_id
               FOR UPDATE
        """), {
            "run_id": run_id
        }).mappings().one_or_none()

        if run is None:
            logger.error("Run record missing for %s during finalization", run_id)
            return {"status": "failed", "reason": "missing_run"}

        if run["entity_type"] != entity_type or run["stats_range"] != stats_range:
            logger.error(
                "Run %s slice mismatch during finalization: run belongs to %s:%s, got %s:%s",
                run_id, run["entity_type"], run["stats_range"], entity_type, stats_range
            )
            return {
                "status": "failed",
                "reason": "slice_mismatch",
                "expected_entity_type": run["entity_type"],
                "expected_stats_range": run["stats_range"],
                "entity_type": entity_type,
                "stats_range": stats_range,
            }

        # Idempotency check: if already finalized, exit cleanly
        if run["status"] in ("published", "superseded", "failed"):
            logger.info("Run %s already finalized with status: %s", run_id, run["status"])
            return {"status": run["status"], "already_finalized": True}

        # Update declared total_records if not set previously
        if run["total_records"] is None and total_records is not None:
            db_conn.execute(sqlalchemy.text("""
                UPDATE excessive_listens_runs
                   SET total_records = :total_records
                 WHERE run_id = :run_id
            """), {"run_id": run_id, "total_records": total_records})
            expected_total = total_records
        else:
            expected_total = run["total_records"] if run["total_records"] is not None else total_records

        # 3. Policy A: Latest-Started-Run-Wins
        # Run may publish ONLY IF its generation equals latest_generation.
        if run["generation"] < state["latest_generation"]:
            logger.info(
                "Run %s (generation %d) superseded by newer started generation %d for %s:%s",
                run_id, run["generation"], state["latest_generation"], entity_type, stats_range
            )
            # Statement 3a: Mark run as superseded
            db_conn.execute(sqlalchemy.text("""
                UPDATE excessive_listens_runs
                   SET status = 'superseded', completed_at = NOW()
                 WHERE run_id = :run_id
            """), {"run_id": run_id})

            # Statement 3b: Purge staging records
            db_conn.execute(sqlalchemy.text("""
                DELETE FROM excessive_listens_staging
                 WHERE run_id = :run_id
            """), {"run_id": run_id})

            return {"status": "superseded", "generation": run["generation"], "latest_generation": state["latest_generation"]}

        # 4. Verification of completeness: ensure all records declared by Spark were staged
        staged_count = db_conn.execute(sqlalchemy.text("""
            SELECT COUNT(*) AS cnt
              FROM excessive_listens_staging
             WHERE run_id = :run_id
        """), {"run_id": run_id}).scalar()

        if staged_count != expected_total:
            logger.error(
                "Run %s verification failed: expected %d records, found %d staged",
                run_id, expected_total, staged_count
            )
            # Statement 4a: Mark run as failed
            db_conn.execute(sqlalchemy.text("""
                UPDATE excessive_listens_runs
                   SET status = 'failed', completed_at = NOW()
                 WHERE run_id = :run_id
            """), {"run_id": run_id})

            # Statement 4b: Purge incomplete staging records
            db_conn.execute(sqlalchemy.text("""
                DELETE FROM excessive_listens_staging
                 WHERE run_id = :run_id
            """), {"run_id": run_id})

            return {"status": "failed", "reason": "record_count_mismatch", "expected": expected_total, "staged": staged_count}

        # 5. Atomically replace production slice
        # Statement 5a: Delete old production slice
        db_conn.execute(sqlalchemy.text("""
            DELETE FROM excessive_listens
             WHERE entity_type = :entity_type
               AND stats_range = :stats_range
        """), {
            "entity_type": entity_type,
            "stats_range": stats_range
        })

        # Statement 5b: Insert staged records into production table
        db_conn.execute(sqlalchemy.text("""
            INSERT INTO excessive_listens (
                user_id, entity_type, stats_range, entity_key,
                entity_name, entity_mbid, artist_name, release_name,
                listen_count, threshold, generation, last_updated
            )
            SELECT user_id, entity_type, stats_range, entity_key,
                   entity_name, entity_mbid, artist_name, release_name,
                   listen_count, threshold, :generation, NOW()
              FROM excessive_listens_staging
             WHERE run_id = :run_id
        """), {
            "generation": run["generation"],
            "run_id": run_id
        })

        # Statement 5c: Purge staging records for this run
        db_conn.execute(sqlalchemy.text("""
            DELETE FROM excessive_listens_staging
             WHERE run_id = :run_id
        """), {"run_id": run_id})

        # Statement 5d: Update published generation and timestamp in slice state
        db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_state
               SET published_generation = :generation,
                   last_published_at = NOW()
             WHERE entity_type = :entity_type
               AND stats_range = :stats_range
        """), {
            "generation": run["generation"],
            "entity_type": entity_type,
            "stats_range": stats_range
        })

        # Statement 5e: Mark run as published
        db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_runs
               SET status = 'published', completed_at = NOW()
             WHERE run_id = :run_id
        """), {"run_id": run_id})

        logger.info("Successfully published generation %d for %s:%s (run %s)", run["generation"], entity_type, stats_range, run_id)
        return {"status": "published", "generation": run["generation"], "records_published": staged_count}


def cleanup_abandoned_staging(db_conn, max_age_hours: int = 6) -> int:
    """Safely purge abandoned runs older than max_age_hours.

    Uses SELECT ... FOR UPDATE SKIP LOCKED so that it never blocks or interferes
    with runs currently undergoing active finalization or chunk insertion.

    Args:
        db_conn: SQLAlchemy database connection.
        max_age_hours: Cutoff age in hours for abandoned in_progress runs.

    Returns:
        The number of abandoned runs cleaned up.
    """
    with _transaction(db_conn):
        # Statement 1: Select and lock candidate abandoned runs
        abandoned_run_ids = db_conn.execute(sqlalchemy.text("""
            SELECT run_id
              FROM excessive_listens_runs
             WHERE status = 'in_progress'
               AND created_at < NOW() - (CAST(:hours AS TEXT) || ' hours')::INTERVAL
               FOR UPDATE SKIP LOCKED
        """), {"hours": max_age_hours}).scalars().all()

        if not abandoned_run_ids:
            return 0

        # Statement 2: Mark abandoned runs as failed
        db_conn.execute(sqlalchemy.text("""
            UPDATE excessive_listens_runs
               SET status = 'failed', completed_at = NOW()
             WHERE run_id IN :run_ids
        """).bindparams(sqlalchemy.bindparam("run_ids", expanding=True)), {
            "run_ids": abandoned_run_ids
        })

        # Statement 3: Delete staging records for these runs
        db_conn.execute(sqlalchemy.text("""
            DELETE FROM excessive_listens_staging
             WHERE run_id IN :run_ids
        """).bindparams(sqlalchemy.bindparam("run_ids", expanding=True)), {
            "run_ids": abandoned_run_ids
        })

        logger.info("Cleaned up %d abandoned excessive_listens runs: %s", len(abandoned_run_ids), abandoned_run_ids)
        return len(abandoned_run_ids)


def get_published_state(db_conn, entity_type: Optional[str] = None, stats_range: Optional[str] = None) -> List[Dict[str, Any]]:
    """Get published generation and freshness information for statistics slices."""
    filters = []
    params: Dict[str, Any] = {}
    if entity_type is not None:
        filters.append("entity_type = :entity_type")
        params["entity_type"] = entity_type
    if stats_range is not None:
        filters.append("stats_range = :stats_range")
        params["stats_range"] = stats_range

    where_clause = ""
    if filters:
        where_clause = "WHERE " + " AND ".join(filters)

    query = sqlalchemy.text(f"""
        SELECT entity_type
             , stats_range
             , latest_generation
             , published_generation
             , last_published_at
          FROM excessive_listens_state
         {where_clause}
         ORDER BY entity_type, stats_range
    """)
    result = db_conn.execute(query, params)
    return [dict(row) for row in result.mappings()]
