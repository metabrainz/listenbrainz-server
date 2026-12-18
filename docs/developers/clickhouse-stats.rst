ClickHouse stats
================

.. toctree::
   :maxdepth: 1

   clickhouse-activity
   clickhouse-listening-activity
   clickhouse-artists
   clickhouse-release-groups
   clickhouse-recordings

Refreshing stats
----------------

Wait for the listen import to finish before requesting fresh stats. Each
command accepts repeated ``--range`` options. Omitting ``--range`` refreshes
all nine ranges. Each range reads the live aggregate tables. A listen written
between two range queries can appear in the later result.

Live ingestion
--------------

A listen is identified by its user, listen time, MessyBrainz ID and creation
time. ``listen_stat_events`` is the live listen store. It holds a listen row for
each listen and a delete row with the same identity when it is deleted. A
redelivered listen replaces the stored row. A delete row hides its listen
whether it arrives before or after it. A history deletion stores a cutoff in
``deleted_user_history_live``, which hides the user's listens created at or
before it from ``effective_listens``.

The mapper publishes mapped listens to ``clickhouse_mapped`` and the outbox
relay publishes deletions to ``clickhouse_deletes``. The writer consumes both.
Stop the writer to pause ingestion.

Stats jobs use dump aggregates while the dump table ``listens`` exists.
Otherwise they read live daily count tables with the same IDs and labels as the
dump aggregates. A recomputation resolves the IDs with the MusicBrainz caches at
that time. Days counted before a cache refresh keep their earlier IDs until they
change again.

Every 30 minutes, cron queues a maintenance job for the ClickHouse query worker.
To queue one by hand, run:

.. code-block:: console

   $ python manage.py clickhouse maintain_live_stats

The job recomputes the counts of every user day with events stored since its
previous run from ``listen_stat_events`` and records the day in
``user_listen_ingestions_live`` for incremental refreshes. A recomputation
replaces the day's counts, so a failed run is repaired by the next one.

A history deletion hides the user's counts until maintenance recomputes all
their days and records them for incremental refresh. If recording the days
fails, the deletion stays pending and the next run retries it even if the
user never submits another listen.

The first run and the upgrade from live stats schema version 1 to version 2
build the count and label tables from all stored listens, one user partition
at a time. Live stats jobs fail until the build completes. Run a single query
worker, so that maintenance never runs alongside another maintenance job or
a stats run.

A daily ``trim_live_stats`` job removes listens deleted more than 30 days ago,
together with their delete rows, and day notifications that no stats range still
needs.

Incremental refreshes
---------------------

Add ``--incremental`` to any of the five commands to refresh users whose listens
have changed in the requested range. This command updates last month's top artists.

.. code-block:: console

   $ python manage.py clickhouse artists --range month --incremental

Each accepted insert, correction or deletion records the user, UTC listen day
and latest submission timestamp in ``user_listen_ingestions``. An ingestion epoch identifies
changes arriving between stats runs, including backdated listens and submissions
with the same timestamp. The worker recomputes each selected user's complete
result for the range.

The worker tracks each stat and range in ClickHouse's ``stats_publications``
table. The first request builds a complete
generation, as does a request after a full dump replacement or any change to
the date window. For example, an ongoing report that now includes another UTC
day is recomputed for everyone. A completed month can refresh incrementally
while the job still covers that same month. A full dump swaps in an empty ingestion index.
An incremental run with no relevant changes and identical range bounds produces
no result messages. Omit ``--incremental`` for a complete refresh, including
changes to shared metadata for users who have no new listen activity.

CouchDB delivery
----------------

Every message identifies the stat, range and bulk generation. The result
consumer chooses the CouchDB database. Each batch contains up to 25 users.

A bulk refresh sends a start message, data batches and an end message. The
consumer creates a new database for that stat and range. The end message
retires older unlocked databases, even if a data batch is still in the queue.
A late batch writes to its run's database. An empty bulk refresh publishes
an empty database.

An incremental refresh sends only data batches. The consumer looks up the
current database for the stat and range and updates the affected user documents
in place. A deletion that removes a user's last listen in the range clears their
report. Each document records its ingestion epoch so a redelivered batch cannot
overwrite a newer result.

The worker advances a range's cursor after RabbitMQ accepts its messages, or
immediately if the range has no changes. The next run can use that cursor
while the consumer is still writing to CouchDB. If publication stops partway
through, the next request retries the affected users for an incremental run
or rebuilds the range for a bulk run. A permanently lost delivery after broker
acceptance can be recovered with a bulk refresh.

Serving stats
-------------

Set the Consul key ``prefer_clickhouse_stats`` to the JSON boolean ``true`` to
serve the stats listed above from ClickHouse-generated CouchDB documents.
The server reads the newest database for the stat and range. While a bulk
refresh is writing that database, some users may still receive their Spark stats.
If the requested user's document is missing or fails to load or validate,
the server reads the Spark stats for the same user and range. With the key
unset or set to ``false``, the server reads Spark stats directly.

Successful responses from the five user stats endpoints listed above temporarily
include ``payload.source``. Its value is ``clickhouse`` or ``spark``, depending on
which system generated the returned stats.
