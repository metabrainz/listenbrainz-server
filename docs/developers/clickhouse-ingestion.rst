ClickHouse listen ingestion and backfill
========================================

ClickHouse receives every listen and deletion as it is committed to the
listens PostgreSQL database. Listens stored before capture began are copied
by a one-time backfill.

Live ingestion
--------------

Each listen insert or deletion also writes a row to ``listen_event_outbox`` in
the same transaction. Apply ``admin/listens/updates/2026-11-26-add-listen-outbox.sql``
to a database that lacks the table; fresh database initialization creates it.
The ``listen_outbox`` service publishes committed outbox rows to RabbitMQ with
publisher confirms. It also takes over unique publication for the MBID mapper,
WebSockets and metadata subscribers.

The ``clickhouse_mapper`` service reads inserts from its own queue bound to the
unique exchange, resolves their mapping and publishes them to
``clickhouse_mapped``. Enable ``clickhouse_mapper_fuzzy`` when the Typesense
search service is provisioned. A listen without a mapping keeps its submitted
metadata. Deletions go directly to ``clickhouse_deletes``. The
``clickhouse_writer`` service consumes both queues and stores the events in
``listen_stat_events``. Stop the writer to pause ingestion. Each queue has a
durable ``.dead`` queue for deliveries that cannot be stored.

A listen is identified by its user, listen time, MessyBrainz ID and creation
time. ``listen_stat_events`` holds a listen row for each listen and a delete
row with the same identity when it is deleted. A redelivered listen replaces
the stored row. A delete row hides its listen whether it arrives before or
after it. A history deletion stores a cutoff in ``deleted_user_history_live``,
which hides the user's listens created at or before it. Query
``effective_listens`` for the surviving listens.

The stats are counted from these events by the maintenance job described in
:doc:`clickhouse-stats`.

Backfill
--------

Deploy the outbox, mapper and writer, check that a test insertion and deletion
reach ClickHouse, then record ``SELECT pg_current_wal_lsn()`` on the primary.
Listens committed after that position arrive live. The backfill copies the
listens stored before it, with the mapping of the Spark dumps.

.. code-block:: console

   $ python manage.py clickhouse backfill --capture-lsn 208/DD683FF0
   $ python manage.py clickhouse backfill --capture-lsn 208/DD683FF0 --status

Substitute the recorded LSN, and repeat the same command to resume. The
backfill reads ``CLICKHOUSE_BACKFILL_DATABASE_URI``, or the listens database
when it is unset. A replica must have replayed past the LSN. Each partition is
read in index order a page at a time, and its checkpoint in
``listen_backfill_progress`` advances after each stored page. Partitions are
read one after another; to read several at once, run one command per
``--partition listen_pNNN``. ``--page-size``, ``--rows-per-second`` and
``--max-pages-per-partition`` limit the load on the source. A page stored twice
is kept once, and a listen also delivered live keeps its live row.

``python manage.py clickhouse verify_backfill --first-user 1 --last-user 1000``
compares the surviving listens of a range of users with PostgreSQL. Concurrent
writes can show as a transient difference.

Once the backfill is complete, run ``maintain_live_stats`` to count the
listens, then request a full refresh of each stat.
