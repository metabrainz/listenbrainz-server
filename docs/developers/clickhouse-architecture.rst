ClickHouse architecture
=======================

ListenBrainz stores every listen and deletion in ClickHouse as it is committed
to PostgreSQL, and counts them per user and day to compute stats. The
management commands queue jobs in PostgreSQL. The ClickHouse query worker
claims the maintenance, stats and popularity jobs. The worker sends stats
and popularity results through RabbitMQ. The ClickHouse result consumer
writes user, entity listener and sitewide stats to CouchDB. It stores
popularity and :doc:`clickhouse-year-in-music` in the listens PostgreSQL database.

.. toctree::
   :maxdepth: 2

   clickhouse-ingestion
   clickhouse-stats
   clickhouse-popularity

Run ``python manage.py clickhouse init_schema`` to queue creation of the
ingestion tables, the shared ``stats_publications`` checkpoint table and
the eight tables that store popularity counts and mappings between runs.
The metadata refresh and live stats maintenance jobs create their own tables.

Metadata caches
---------------

Run ``python manage.py clickhouse update_metadata_cache`` to queue the
ClickHouse equivalent of Spark's ``import.pg_metadata_tables`` job.
The worker reads MusicBrainz PostgreSQL through ``MB_DATABASE_URI`` and
refreshes the following ClickHouse tables.

* ``artist_country_cache`` contains three-letter ISO country codes.
  ``artist_credit_cache`` preserves credit positions and join phrases.
* ``recording_length_cache`` includes recording redirects.
  ``recording_artist_cache``, ``release_metadata_cache``, and
  ``release_group_metadata_cache`` preserve the order of artist credits.
* ``release_group_membership_cache`` maps each release MBID to its release
  group's integer ID and MBID for popularity calculations. It includes the
  MBIDs of releases that were merged into another release.
* The recording, artist, and release-group tag and genre caches are all keyed
  by recording MBID. For example, ``artist_genre_cache`` contains genre counts
  contributed by the recording's credited artists.

The job also builds ``artist_metadata_cache`` with the MusicBrainz integer
artist ID, MBID, and canonical name for every artist, including those without
a country match. It refreshes ``recording_feedback_cache`` from ListenBrainz
PostgreSQL. With MusicBrainz unconfigured, only the feedback cache refreshes.

For each cache, the worker streams rows into a session-local ClickHouse
table, then replaces the live table's single partition atomically. Readers
keep the previous contents if loading fails. ClickHouse discards temporary
tables when the session expires. MusicBrainz is read from a hot standby, which
may cancel a long query to continue replication, so the worker reloads a table
up to four times if PostgreSQL cancels its query or drops the connection.
Retrying the job refreshes all caches.
If jobs overlap, the last successful publication wins for each table.

Daily counts
------------

Each stat reads a count table keyed by user, UTC day and entity:
``hourly_listen_counts_live``, ``user_artist_stats_daily_live``,
``user_release_group_stats_daily_live`` and ``user_recording_stats_daily_live``.
The artist, release group and recording counts have label tables with the names
and MusicBrainz IDs of the counted entities. The maintenance job recomputes the
counts and labels of each user day with new events from the surviving listens of
that day, so a recount always replaces the day's previous counts.

Adding a count
--------------

Declare a ``ListenAggregate`` in
``listenbrainz/clickhouse/query_worker/listens/aggregate_tables.py`` with the
table name, its columns and a SELECT over ``{source}``, the listens being
counted, each with ``delta = 1``. Add it to ``COUNTS`` in
``listenbrainz/clickhouse/ingestion/stats.py`` with the key under which a
recount replaces a count, and raise ``CURRENT_VERSION``. The next maintenance
run then installs the tables again and counts every stored listen.
