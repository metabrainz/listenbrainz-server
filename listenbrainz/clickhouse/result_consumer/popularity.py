"""Swap complete popularity tables on rebuilds and replace changed rows directly on increments."""
import csv
import io
import logging

from psycopg2.extras import execute_values
from psycopg2.sql import SQL, Identifier

from listenbrainz.clickhouse.popularity_messages import COLUMNS
from listenbrainz.db import listens as listens_db
from listenbrainz.db.popularity import get_all_popularity_datasets


logger = logging.getLogger(__name__)
DATASETS = {dataset.base_table_name: dataset for dataset in get_all_popularity_datasets()
            if dataset.base_table_name in COLUMNS}


def _replace_counts(cursor, dataset, data):
    """Reuse the dataset's absolute upsert and delete keys that lost their last play."""
    keys = [field for field in COLUMNS[dataset.base_table_name] if field.endswith("_mbid")]
    updates, removals = [], []
    for row in data:
        plays, users = row["total_listen_count"], row["total_user_count"]
        if plays == users == 0:
            removals.append(tuple(row[key] for key in keys))
        elif plays >= users > 0:
            updates.append(row)
        else:
            raise ValueError(f"Inconsistent popularity counts for {dataset.base_table_name}")
    if updates:
        query, template, values = dataset.get_inserts({"only_inc": True, "data": updates})
        execute_values(cursor, query, values, template, page_size=len(values))
    if removals:
        query = SQL("DELETE FROM {} WHERE ({}) IN (%s)").format(
            Identifier(dataset.schema, dataset.base_table_name), SQL(", ").join(map(Identifier, keys))
        )
        execute_values(cursor, query, removals, page_size=len(removals))


def handle_start(message):
    """Prepare staging tables for a full rebuild."""
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        for dataset in DATASETS.values():
            dataset.create_table(cursor)


def handle_batch(message):
    """Apply incremental totals directly or append a full batch to its staging table."""
    dataset = DATASETS[message["table"]]
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        if message["incremental"]:
            _replace_counts(cursor, dataset, message["data"])
        else:
            rows = io.StringIO()
            csv.DictWriter(rows, COLUMNS[message["table"]]).writerows(message["data"])
            rows.seek(0)
            cursor.copy_expert(SQL("COPY {} FROM STDIN WITH (FORMAT CSV)").format(dataset.staging_table), rows)


def handle_end(message):
    """Index the staging tables and swap all five tables together."""
    with listens_db.engine.begin() as conn, conn.connection.cursor() as cursor:
        for dataset in DATASETS.values():
            dataset.create_indices(cursor)
            cursor.execute(SQL("ANALYZE {}").format(dataset.staging_table))
        for dataset in DATASETS.values():
            dataset.rotate_tables(cursor)
    logger.info("Finished popularity full rebuild")
