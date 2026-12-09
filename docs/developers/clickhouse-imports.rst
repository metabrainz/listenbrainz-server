ClickHouse listen imports and deletions
=======================================

Start with a full dump to populate ClickHouse. Once it succeeds, use the
incremental import to catch up with subsequent dumps.

.. code-block:: console

   $ python manage.py clickhouse import_full_dump
   $ python manage.py clickhouse import_incremental_dump

Run one import or schema initialization at a time. Import preparation removes
leftover staging tables. See :doc:`../maintainers/dumps` for operational details.

.. _analytics-listen-recording-selection:

Recording selection for analytics
---------------------------------

ClickHouse uses the recording metadata in the full or incremental Parquet dump.
For each listen, the exporter first selects the user's manual mapping, the
automatic mapping, or a mapping from other users, in that order. If the selected
mapping has a cached artist credit ID, the exporter uses its recording, artist,
and release metadata together. Otherwise it falls back to the submitted metadata
as a whole, including any submitted recording MBID.

The listen history API and personal listen history exports give a submitted
recording MBID first priority. A listen with a conflicting submitted MBID and
mapping can therefore appear under different recordings in history and analytics,
even after a full analytics import.

Staging and publication
-----------------------

During import, the worker loads the dump's Parquet rows into a private staging
table. This lets an incomplete file load be discarded. The importer applies
deletion records to stored and staged listens. For a full dump it swaps the
completed staging table into ``listens``. For an incremental dump it merges
new listen keys and keeps the newest submission for each key. When replacing
existing submissions, it applies the changes to a clone before swapping it in.

A full import builds its change stream, views and aggregates from the staged
Parquet files, including aggregates newly introduced on an existing installation.
Once the replacement is ready, the worker detaches the live source view,
publishes the lookups, aggregates and listens, and reattaches the view last.
If publication fails, the worker rebuilds the aggregates from the published
listens. If the worker stops before it can repair them, the detached view
triggers recovery before the next stats read or incremental import.
Incremental imports feed the live stream described in :doc:`clickhouse-architecture`.

Applying deletions
------------------

Each import copies completed listen deletions and per-user history cutoffs
from PostgreSQL into ClickHouse. An individual deletion matches a specific
listen version. A history deletion removes a user's listens created before
the cutoff. ClickHouse retains these records so replaying an older dump
cannot restore deleted listens. An incremental import applies pending
deletions even when there are no new dump files.

Interrupted imports
-------------------

If an import stops partway through a live write, aggregate counts can diverge
from the stored listens. Retrying the incremental import can apply a change
twice. To restore consistent counts, run a full dump import and catch up with
incremental dumps before refreshing stats.
