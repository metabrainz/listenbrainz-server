Entity listeners
================

The ClickHouse worker calculates the top listeners, total plays and distinct
listener count for each MusicBrainz artist and release group. Refreshes are
manual. The listener API and scheduled Spark jobs continue to use the
existing Spark databases.

Running a comparison
--------------------

Verify the historical backfill and refresh the MusicBrainz caches before
the first comparison. Deploy the ClickHouse result consumer before the
query worker. To refresh both reports for last month, run

.. code-block:: console

   $ python manage.py clickhouse entity_listeners --range month

Use ``--entity artists`` or ``--entity release_groups`` to select one report.
Both ``--entity`` and ``--range`` can be repeated. Omitting both refreshes
both reports over all nine ranges.

The job reads existing live counts. To include pending changes, run
``python manage.py clickhouse maintain_live_stats`` separately before
refreshing listeners. Each refresh rebuilds the selected reports in full
using the UTC periods at job start, as in :doc:`clickhouse-artists`.
Allow space for ClickHouse to spill sorting and aggregation to disk,
especially for ``all_time``.

Counting listeners
------------------

* Each artist in a credit receives a play. The worker combines daily
  counts for each listener by artist MBID, even if a cache update changed
  the internal ID. As in Spark, artists must appear in
  ``artist_country_cache``. Their country can be unknown.
* Editions of a release group count together. Only matched group IDs from
  :doc:`clickhouse-release-groups` qualify. The current group cache supplies
  the title, artist credit and cover art.

ClickHouse lists the top 10 listeners by play count, breaking ties by
descending ListenBrainz user ID. All plays and all distinct listeners
contribute to the totals. For comparison, Spark's ``rank < 10`` filter
keeps only the first nine listeners.

Storage and recovery
--------------------

Each entity and range gets a new CouchDB database named
``clickhouse_<entity>_listeners_<range>_<run_id>``. Documents are keyed
by MBID and store listener user IDs. For example, compare the same artist
MBID in ``clickhouse_artists_listeners_month_<run_id>`` and
``artists_listeners_month_<date>``.

The consumer writes batches into the new database and retires older
generations on the end message. A replacement can be empty if all listens
were deleted. Wait for the consumer to finish before comparing results.
If a job stops midway or a batch is lost, rerun the affected entity and
range.
