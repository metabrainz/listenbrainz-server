ClickHouse stats
================

.. toctree::
   :maxdepth: 1

   clickhouse-activity
   clickhouse-listening-activity
   clickhouse-artists
   clickhouse-release-groups
   clickhouse-recordings
   clickhouse-entity-listeners
   clickhouse-sitewide
   clickhouse-year-in-music

Refreshing stats
----------------

The stats jobs read the counts of the maintenance job described below. Each
user, entity listener and sitewide command accepts repeated ``--range``
options. Omitting ``--range`` refreshes all nine ranges.
Each range reads the live count tables. A listen written
between two range queries can appear in the later result. For a single UTC
calendar year, use :doc:`clickhouse-year-in-music` with ``--year``.

Maintenance
-----------

The writer stores listens and deletions as events (see :doc:`clickhouse-ingestion`).
The count tables use IDs and labels resolved with the MusicBrainz caches at the
time of each recount. Days counted before a cache refresh keep their earlier IDs
until they change again.

Cron queues maintenance before user stats every four hours.
To queue a maintenance job by hand, run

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

Incremental user stats
----------------------

Add ``--incremental`` to a user stats command to refresh users whose listens
have changed in the requested range. This command updates last month's top artists.

.. code-block:: console

   $ python manage.py clickhouse artists --range month --incremental

Each maintenance run records the user, UTC listen day and latest submission
timestamp of every recounted day in ``user_listen_ingestions_live``. An ingestion epoch identifies
changes arriving between stats runs, including backdated listens and submissions
with the same timestamp. The worker recomputes each selected user's complete
result for the range.

For :doc:`clickhouse-popularity`, maintenance also records the earliest
creation time among events received in the scan and whether any were
deletions. Older plays already on the same day do not affect that minimum.
History deletions and notifications written before the upgrade always
request a recount. Maintenance adds the columns to existing tables in place.

When a range grows, the worker checks the latest counts on the added days.
A listen deleted before the previous refresh cannot trigger an update on its
own. The worker also clears reports for users with pending history deletions,
even if maintenance has yet to record the affected days.

The worker tracks each stat and range in ClickHouse's ``stats_publications``
table. The first request builds a complete
generation, as does a request after the count tables are reinstalled or a change of
period. A completed month can refresh incrementally while the job still covers
that same month. An ongoing range, such as ``this_week``, that now includes
another UTC day refreshes incrementally too: it adds the users with listens on
the new days to those with changes. ``all_time`` is extended the same way, although its end moves
each day: a user without changes keeps the ``to_ts`` of their last update. Listening activity lists
every bucket of the range for each user, so its ranges are rebuilt when a bucket is added, which is
each day for its ongoing ranges.
An incremental run with no relevant changes produces no result messages. Omit ``--incremental`` for a complete refresh, including
changes to shared metadata for users who have no new listen activity.

User stats delivery
-------------------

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

Serving user stats
------------------

Set the Consul key ``prefer_clickhouse_stats`` to the JSON boolean ``true`` to
serve supported user stats from ClickHouse-generated CouchDB documents.
The server reads the newest database for the stat and range. A missing
or invalid document returns no data. With the key unset or set to
``false``, the server reads Spark user stats directly.

Successful responses from the migrated user stats endpoints temporarily
include ``payload.source``. Its value is ``clickhouse`` or ``spark``, depending on
which system generated the returned stats.
