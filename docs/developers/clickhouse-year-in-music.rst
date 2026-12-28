Year in Music
=============

Run a comparison
----------------

Use one ClickHouse query worker and one ordered result consumer. Check the
historical backfill first, including earlier years for discoveries. Refresh
the MusicBrainz caches with ``python manage.py clickhouse update_metadata_cache``.
If the live stats installation predates the genre cache, complete
``python manage.py clickhouse backfill_genre_counts`` before requesting genre
activity. See :doc:`clickhouse-ingestion` and :doc:`clickhouse-stats`.

The start message recreates the staging table for the year. Each batch
merges reports by user. The end message swaps the staged table into place.
Wait for earlier messages to drain before retrying a job.

Comparisons read the existing live counts. To include
listens and deletions since the last scheduled maintenance, run
``python manage.py clickhouse maintain_live_stats`` separately and wait for
it to finish before queuing Year in Music.

Queue one UTC calendar year, or repeat ``--stat`` for a smaller comparison.

.. code-block:: console

   $ python manage.py clickhouse year_in_music --year 2025
   $ python manage.py clickhouse year_in_music --year 2025 --stat top_artists --stat artist_map

Each successful comparison replaces ``statistics.clickhouse_year_in_music_2025``
in the listens database with just the requested reports. The site continues to
use ``statistics.year_in_music_2025`` and its existing covers.

For example, after a full comparison, check for missing listeners and
differences in annual counts.

.. code-block:: sql

   SELECT user_id, live.data->'total_listen_count' AS published,
          ch.data->'total_listen_count' AS comparison
     FROM statistics.year_in_music_2025 AS live
     FULL JOIN statistics.clickhouse_year_in_music_2025 AS ch USING (user_id)
    WHERE live.data->'total_listen_count' IS DISTINCT FROM ch.data->'total_listen_count';

Backdated listens, deletions and metadata changes can explain differences
from an earlier snapshot. The reports use the same live labels as the other
ClickHouse stats.

Reports
-------

* ``total_listen_count``, ``day_of_week`` and ``listens_per_day`` use UTC
  hourly counts. Weekday ties start with Monday. The calendar includes
  inactive days. ``total_listening_time`` uses recording lengths in seconds
  and counts 180 seconds for each listen with an unknown length.
* ``top_artists``, ``top_recordings`` and ``top_release_groups`` retain 50
  entries and store the full distinct counts. ``artist_map`` groups the top
  50 artists by country, omitting those without a known country. ``artist_evolution_activity`` includes
  every credited artist by month.
* ``most_listened_year`` returns the full distribution of first release
  years. ``new_releases_of_top_artists`` uses the 50 most played credits
  and up to five new release groups per artist.
* ``genre_activity`` keeps ten genres per hour. ``top_genres`` counts tag
  votes once per recording and genre, preferring recording votes, then
  release group votes, then artist votes. It includes ties at rank 25.
* ``total_new_artists_discovered`` counts artists first heard during the
  requested year, using listening history back to 2002. Each credited
  artist counts once, including artists heard in collaborations.
