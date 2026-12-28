Sitewide stats
==============

Run ``python manage.py clickhouse cron_refresh_sitewide_stats`` to queue one
job for all eight reports over all nine ranges.

To refresh selected reports, repeat ``--range`` and ``--stat`` as needed.
Omitting either option selects all values for it.

.. code-block:: console

   $ python manage.py clickhouse sitewide_stats --range month --stat artists --stat artist_map

Both commands read the existing live counts. Cron queues maintenance every
four hours before refreshing user stats. To include more recent changes,
run ``python manage.py clickhouse maintain_live_stats`` and wait for it to
finish before refreshing sitewide reports. If maintenance fails, rerun it
first to avoid publishing partial counts.

For example, compare ``clickhouse_artists_month`` with ``artists_month`` in
``sitewide_stats_current``. The existing Spark command and API use the
unprefixed keys.

Rankings and activity
---------------------

The worker uses the same UTC periods as :doc:`clickhouse-artists`. Each
listener contributes at most 500 plays per entity over the entire range.
The worker ranks the combined counts, retains up to 1,000 entries and
reports the distinct count before truncation. It reads all users' daily
counts, including entities outside their personal top 1,000.

* ``artists`` counts individual artists in each credit. Before applying the
  cap, the worker looks up each MBID's current MusicBrainz name and combines
  counts with the same MBID and case-insensitive name, even if a cache update
  changed the internal artist ID or name. Without a match, the submitted name
  is used, as in Spark.
  ``artist_map`` ranks the artists with MusicBrainz IDs separately, then
  groups those with a known country by country.
* ``release_groups`` combines editions. ``era_activity`` counts uncapped
  plays by the group's first release year, starting at 1800.
* ``recordings`` and ``releases`` distinguish editions. The worker combines
  case variants before applying the cap. Releases use the cached album
  title and artist credit when available. Both reports use the current
  release cover art.
* ``artist_evolution_activity`` counts uncapped plays of credited recordings
  for the top 20 artists across the range, grouped by time unit. When
  neither recording nor release rankings are requested, the worker sums
  plays by recording and time unit across all listeners before looking up
  MBIDs, skipping the temporary table used for rankings.
* ``listening_activity`` counts all listens using the comparison periods
  and zero-filled buckets described in :doc:`clickhouse-listening-activity`.

Deployment and recovery
-----------------------

Verify the historical backfill and refresh the MusicBrainz caches before
the first comparison. Deploy the ClickHouse result consumer before the
query worker. Allow temporary disk space for the recording
counts and labels, sorting and aggregation, especially for ``all_time``.

Each result message replaces one ``clickhouse_<stat>_<range>`` document
in ``sitewide_stats_current``. This includes empty reports. The user stats
preference has no effect on these documents.

The worker sets ``stats_epoch`` to the refresh start time in Unix
microseconds on the ClickHouse server. This orders full replacements even
when a rebuild or restore resets the ingestion counter. CouchDB ignores
older or duplicate results. Readers can see reports from different runs
while a refresh is in progress. After a failed job or lost delivery, rerun
``sitewide_stats`` for the affected ranges.
