How ClickHouse calculates popularity
====================================

Popularity measures total plays and distinct listeners. Suppose a listener
played a recording twice last week and once more this week. This week's
refresh adds one play and no new listener. If the listener later deletes
all three plays, the recording loses three plays and one listener. To get
both numbers right, the worker stores **how many plays each user
contributed** to each recording.

The ``clickhouse init_schema`` job calls ``ensure_popularity_schema()`` in
``listenbrainz/clickhouse/query_worker/popularity_queries/schema.py``.
It creates five ``popularity_user_*`` tables for lifetime counts and three
``popularity_saved_*`` tables for artist IDs, recording IDs and release
group membership. These tables persist across refreshes. The worker creates
the temporary tables for each calculation in its own ClickHouse session.

In ``query_worker/popularity.py``, ``_refresh()`` checks that all eight
tables exist before starting a run. An incremental refresh needs a
completed ClickHouse checkpoint. Without one, the worker rebuilds from
history. Both paths use one snapshot of listens for all five tables.

The worker updates one contribution table, reads the new totals and
queues them through RabbitMQ before moving to the next table. A separate
consumer writes the results to PostgreSQL. The worker can start the next
refresh while the consumer is still loading the previous one.

.. image:: ../images/clickhouse-popularity-flow.svg
   :align: center
   :alt: For each table, the worker saves per-user counts and queues totals from the updated rows. The worker saves the checkpoint after RabbitMQ confirms all messages. The consumer writes to PostgreSQL independently.

Selecting listens for a refresh
-------------------------------

Two values in the ``popularity`` row of ``stats_publications`` answer
different questions.

* **Which changes need processing?** The worker reads
  ``user_listen_ingestions_live`` from the saved ingestion epoch
  (inclusive) to the new epoch (exclusive). Each notification identifies a
  user and a UTC day on which they played music. The saved epoch also tells
  ``trim_live_stats`` which notifications to retain.
* **Which plays could we have counted before?** The saved
  ``max_created_us`` is the greatest creation time seen in the published
  input so far, in UTC microseconds. A listen keeps its creation time on
  redelivery. A strictly newer creation time proves the play is new to
  the published counts.

In ``ingestion/stats.py``, ``_recount_days()`` finds events by the time they
arrived in ClickHouse (``inserted_at``). It groups those arrivals by user
and UTC play date (``listened_at``), then records the earliest submission
time (``created``) among the arrivals in each group. A play from 2005
submitted today can therefore qualify as an addition even if that day
already contains other plays.

.. image:: ../images/clickhouse-popularity-selection.svg
   :align: center
   :alt: A deletion, possible replay or group membership change triggers a recount of the user's entire surviving history. Otherwise the worker adds only newer plays on notified days to the saved counts.

In ``snapshot.py``, ``CHANGED_DAYS`` combines notifications by user and day.
``RECOUNT_USERS`` selects a user if **any** of their days has
``force_recount`` set or ``earliest_created_us <= max_created_us``.
Deletions, history cutoffs and older notifications missing these fields
force a recount. The time comparison catches ties, delayed deliveries and
replays that may carry corrected mappings. A user who adds plays and
deletes others in the same interval gets one recount covering both.
The worker also recounts listeners affected by a change in release group
membership, even if they have no listen notifications.

``INCREMENTAL_SOURCE`` reads all surviving plays for those users. For
everyone else with notifications it reads only newer submissions on the
notified days. A full rebuild reads every user's history. All paths start
at 2002-01-01 UTC and apply the same ``FINAL`` and history cutoff rules as
``effective_listens``. Filtering on the stored ``(user_id, day)`` key lets
ClickHouse skip unrelated days.

Resolving integer IDs
---------------------

``popularity_snapshot()`` materializes the selected listens with their
MusicBrainz identifiers (MBIDs) in ``popularity_source``. All five outputs
use this selection. In ``mappings.py``, ``staged_mappings()`` resolves
artist and recording MBIDs using ``artist_metadata_cache`` and
``recording_length_cache``.

* A cache hit supplies a positive MusicBrainz integer ID.
* An uncached artist or recording MBID gets a unique negative ``Int32``
  within its entity type. Recording redirects also get negative IDs so
  the original recording MBID keeps its own counts.
* A missing MBID stays absent. A listen with a recording MBID but no
  release MBID still contributes to recording popularity.

``popularity_saved_artist_keys`` and ``popularity_saved_recording_keys``
keep assignments stable until a full rebuild. If one user played a
recording under ID ``-7`` before the cache caught up, later users also
contribute to ``-7``.

For release groups, ``release_groups.py`` maps each release MBID directly
to a group ID using ``release_group_membership_cache``. An uncached
release gets a temporary negative key. It has no group MBID to publish,
so ``group_keys()`` excludes it from the output until the cache catches up.
``popularity_saved_group_membership`` records the mapping at the last
refresh so the worker can detect changes.

``INTEGER_LISTENS`` produces ``popularity_input`` with one row per selected
listen. The ``artist_ids`` array preserves the order and multiplicity of
the original artist credits.

Five contribution tables and their outputs
------------------------------------------

In ``snapshot.py``, ``update_popularity()`` steps through ``COUNT_QUERIES``
in the order below. For each query, ``update_counts()`` in
``contributions.py`` writes lifetime counts by user and integer key.
``totals_query()`` then aggregates those counts and looks up the MBIDs
that PostgreSQL uses in the ``popularity`` schema.

.. list-table::
   :header-rows: 1
   :widths: 27 38 35

   * - Query module
     - ClickHouse table
     - PostgreSQL output
   * - ``artists.py``
     - ``popularity_user_artist``
     - ``artist``
   * - ``recordings.py``
     - ``popularity_user_recording``
     - ``recording``
   * - ``release_groups.py``
     - ``popularity_user_release_group``
     - ``release_group``
   * - ``recordings.py``
     - ``popularity_user_artist_recording``
     - ``top_recording``
   * - ``release_groups.py``
     - ``popularity_user_artist_release_group``
     - ``top_release_group``

Global recording and release group queries count each play once when the
ID is present. The artist and per-artist queries use ``ARRAY JOIN`` to count each
credit, including repeated credits. The ``top_*`` tables keep every pair.
Readers choose the ranking and limit.

Following one recording through an incremental refresh
------------------------------------------------------

Suppose recording 101 had six plays from two listeners. User 1 adds three
plays, user 2 deletes their history and user 3 plays the track twice for
the first time. ``recordings.USER_COUNTS`` returns three plays for user 1
and two for user 3. User 2 has no surviving input row.

In ``contributions.py``, ``_changes()`` compares the input with the saved
counts. For additions, it looks up the keys in the new plays and adds
those plays to the previous counts. For a recount, it replaces every
saved count for that user with the surviving count. This gives user 2
a count of zero even though the input contains no row for them.

.. list-table:: Changes for recording 101
   :header-rows: 1

   * - User
     - Previous plays
     - Current plays
     - ClickHouse write
   * - 1
     - 2
     - 5
     - Replace the count with 5
   * - 2
     - 4
     - 0
     - Mark the row as deleted
   * - 3
     - 0
     - 2
     - Insert a count of 2

``update_counts()`` writes the changed contributions to
``popularity_user_recording`` **before** the worker calculates the totals.
A ``FINAL`` read now returns five plays for user 1 and two for user 3.
It omits user 2's deleted row.

In ``totals.py``, ``totals_query()`` checks whether the play or listener
total changed for each key. If the only change is that one listener
replaces another with the same play count, the worker keeps the new
contributions and skips that key.

Recording 101 gained a play, so the worker reads all its current
contributions, including those of listeners with no recent activity.
For this recording the aggregation is equivalent to the following query.

.. code-block:: sql

   SELECT sum(listen_count) AS total_listen_count,
          countIf(listen_count > 0) AS total_user_count
     FROM popularity_user_recording FINAL
    WHERE recording_id = 101

The worker sends **seven plays and two listeners**. Replacing the same
row twice still leaves seven plays.

The full query also includes one zero count for each changed key. This
leaves both totals unchanged and keeps the key in the result when its
last listener disappears. In that case the consumer receives two zeros
and deletes the PostgreSQL row.

Each output uses its own saved table as a baseline. Each table's sorting
key starts with ``user_id``, so finding every listener of a changed
recording can scan many saved counts. This step reads no raw listens.

When a release moves between groups
-----------------------------------

Suppose one listener played release A three times and release B twice.
Both belong to group G. MusicBrainz moves A to group H. The user submits
no new plays.

.. image:: ../images/clickhouse-popularity-groups.svg
   :align: center
   :alt: Moving release A gives group H three plays and one listener. Group G loses three plays but keeps the listener through the two plays of release B.

The saved count for G is five. It does not say which plays came from A.
``RECOUNT_USERS`` in ``release_groups.py`` compares the saved membership
with the current cache. When A moves, it selects everyone with a saved
contribution to G. This can include listeners who only played B. The
worker rereads their surviving history and groups it using the current
mapping. A listener who only played H needs no recount.

For this listener, G keeps two plays and one listener. H gains three
plays and one listener. The same calculation runs for artist-group pairs.
If a group loses its last play, ``group_keys()`` retains the old MBID
for this refresh so the worker can send a zero count to PostgreSQL.

When an unknown release gains a group, only listeners with its negative
key need a recount for that change. If the mapping disappears, the worker
recounts the old group's listeners and assigns a temporary negative key
to the unresolved release.

Temporary table lifetimes
-------------------------

The input and ID mappings stay available for the whole run. An incremental
refresh uses two temporary tables for the current output.

* ``popularity_new_counts`` holds the input counts and identifies which
  saved keys to look up. ``update_counts()`` drops it as soon as the
  comparison is ready.
* ``popularity_changes`` holds the previous and current counts for each
  changed user and key. The worker uses it to write the contributions
  and select keys to publish. It drops the table when the stream closes,
  before starting the next output.

A full rebuild skips both temporary tables. For each output the worker
truncates the contribution table, fills it directly from the shared input
and reads totals for all keys.

What goes on the result queue
-----------------------------

``_messages()`` yields dictionaries to the shared query worker. It serializes
each message to JSON, compresses it with Zstandard and waits for RabbitMQ
to accept it. If serialization fails or RabbitMQ rejects a message,
the worker fails the job immediately. Each ``clk_popularity`` batch
carries up to 5,000 rows for one table.

A full rebuild wraps its batches in ``clk_popularity_start`` and
``clk_popularity_end``. An incremental refresh sends only data batches
with ``incremental`` set to ``true``.
For example, one batch could update recording 101.

.. code-block:: json

   {
     "type": "clk_popularity",
     "incremental": true,
     "table": "recording",
     "data": [
       {
         "recording_mbid": "00000000-0000-0000-0000-000000000101",
         "total_listen_count": 7,
         "total_user_count": 2
       }
     ]
   }

With live stats enabled, ``_refresh()`` writes the new epoch to
``stats_publications`` with ``max_created_us`` set to ``NULL`` before
updating the first contribution table. Even a failure before the first
batch can leave ClickHouse partly updated. If the run stops here,
``_previous_publication()`` finds no usable cutoff on the next incremental
run, so the worker rebuilds from history.

After the last table's batches, ``update_popularity()`` saves the ID
mappings. A full rebuild then sends its end message. The worker saves
the new cutoff once RabbitMQ has confirmed all messages and the mappings
are saved. An incremental refresh with unchanged totals can complete
without sending any messages.

How the consumer publishes to PostgreSQL
----------------------------------------

``result_consumer/popularity.py`` handles full rebuilds and increments
separately, like the :doc:`user stats consumer <clickhouse-stats>`.

.. list-table::
   :header-rows: 1
   :widths: 23 37 40

   * - Handler
     - Full rebuild
     - Incremental refresh
   * - ``handle_start()``
     - Create five ``_tmp`` tables
     - No start message
   * - ``handle_batch()``
     - ``COPY`` totals into staging
     - Upsert or delete live rows
   * - ``handle_end()``
     - Index and swap the tables
     - No end message

Each incremental batch replaces the counts for its keys and deletes rows
with zero plays in one transaction. Readers can see the new artist total
while the recording batch is still in the queue. A full rebuild publishes
all five tables together when the consumer handles the end message.

The consumer relies on queue order. It keeps no PostgreSQL checkpoint,
so a missed batch can leave stale counts and a delayed batch can overwrite
newer totals. A manual full rebuild restores all five tables.

See :doc:`clickhouse-popularity` for refresh commands and recovery.
