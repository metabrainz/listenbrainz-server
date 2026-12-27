ClickHouse popularity
=====================

Each Sunday at 10:00 cron runs ``python manage.py clickhouse cron_refresh_popularity``.
This queues live stats maintenance to record recent changes, followed by one
incremental refresh of five ListenBrainz popularity tables. The worker
counts artists, recordings and release groups, plus recordings and release
groups per artist. Readers combine these counts with the corresponding
``popularity.mlhd_*`` tables produced by Spark.

ClickHouse leaves ``popularity.release`` and ``popularity.top_release``
untouched. The release API and Fresh Releases still query
``popularity.release``. Once the scheduled Spark popularity job stops,
the release tables retain their last values unless updated separately.

.. toctree::
   :maxdepth: 1

   clickhouse-popularity-calculation

Running a refresh
-----------------

Before the first publication, verify the historical backfill as described in
:doc:`clickhouse-ingestion`. Deploy ``clickhouse_result_consumer`` before
the query worker. Configure ``MB_DATABASE_URI`` on the worker.

Run a single consumer so it processes messages in queue order. It needs
permission to create, write and rotate tables in the listens database's
``popularity`` schema. It is the sole writer of these five tables.

Run these commands in order for the first publication, including on an
existing ClickHouse installation. Use the same sequence when replacing a
baseline that stored per-release contributions. Each command queues a job.
Check the worker logs for completion before starting the next step.

.. code-block:: console

   $ python manage.py clickhouse init_schema
   $ python manage.py clickhouse update_metadata_cache
   $ python manage.py clickhouse maintain_live_stats
   $ python manage.py clickhouse popularity

``init_schema`` creates the five contribution tables and three mapping
tables and adds ``max_created_us`` to ``stats_publications`` if needed.
Rerunning it preserves the counts, mappings and checkpoint when all eight
tables exist. Weekly refreshes reuse these tables.

Check the worker logs for key counts, row counts per table and elapsed
time. Incremental runs also log the number of staged listens and how many
users took the additions and recount paths. Check the **consumer logs**
for the outcome of the PostgreSQL load.

* ``python manage.py clickhouse popularity --incremental`` uses the latest
  maintenance notifications. The worker builds a complete baseline on the
  first run and when upgrading a checkpoint that lacks ``max_created_us``.
  Run maintenance first to include changes that arrived since its last run.
* ``python manage.py clickhouse popularity`` forces a full rebuild, including
  all integer mappings.
* ``python manage.py clickhouse cron_refresh_popularity`` queues both jobs
  in their scheduled order.

Use one query worker as described in :doc:`clickhouse-stats`. A job's claim
expires after six hours. Allow disk space for the five persistent contribution
tables and three ID mappings in ClickHouse, the shared input snapshot and
any aggregations that spill to disk. Incremental refreshes keep temporary
counts for one table at a time. Full rebuilds need space in PostgreSQL for
a second copy of the tables and indexes.

Publication and recovery
------------------------

The worker updates one ClickHouse contribution table, calculates totals
from the updated counts and queues the results before moving to the next
table. The consumer reads the shared ClickHouse result queue and writes
the totals to PostgreSQL.

* **Incremental refreshes** send replacement totals for changed keys.
  The consumer commits each batch directly to the live tables. Readers
  can see one table updated before another.
* **Full rebuilds** load staging tables between the start and end messages.
  On the end message, the consumer indexes and swaps all five tables
  in one transaction.

Cached API responses can retain old counts for up to a day.

With live stats enabled, the worker clears the creation cutoff in
``stats_publications`` before changing any contributions. It saves the new
cutoff once it has saved the ID mappings and RabbitMQ has accepted all
messages. If individual contributions change but all play and listener
totals stay the same, an incremental run advances the checkpoint without
sending any batches.

If the worker stops while the cutoff is ``NULL``, the next incremental
job rebuilds from history. This applies even if the worker failed before
sending its first batch. The worker can finish while the consumer is
offline, so a saved cutoff does not guarantee that PostgreSQL is up to date.

If PostgreSQL disconnects, RabbitMQ redelivers unacknowledged messages
when the consumer reconnects. Check the queue and consumer logs for
failed or missing batches. The consumer does not track delivery progress.
A missed increment can leave a count stale until that key changes again.
A missing batch during a full rebuild can leave the swapped tables incomplete.

If a contribution or mapping table is missing, the worker stops before
sending results. Run ``python manage.py clickhouse init_schema`` again.
It clears only the popularity checkpoint before creating missing tables,
so even a subsequent ``--incremental`` job rebuilds from history.

After fixing a load error or discovering missing or out-of-order results,
**queue a full rebuild** with ``python manage.py clickhouse popularity``.
Also rebuild if you manually truncate or replace a ClickHouse source,
contribution or mapping table, or replace a live PostgreSQL popularity
table. The worker checks table names and cannot detect these changes.
