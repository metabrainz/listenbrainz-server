Listen sources
==============

Run ``python manage.py clickhouse listen_sources --range month`` to refresh
how many listens each user played with each music service or program. The
scheduled ``cron_refresh_live_stats`` also refreshes it incrementally.

Source of a listen
~~~~~~~~~~~~~~~~~~

Each listen delivered to the ClickHouse event store, live or backfilled, has a
``listen_source`` column. It holds the first of these ``additional_info``
fields that the listen has, with surrounding whitespace removed and at most
100 characters kept:

#. ``music_service``
#. ``music_service_name``
#. ``listening_from``
#. ``media_player``
#. ``submission_client``

A music service says more about where a listen was played than the program
that played it, which says more than the client that submitted it. Listens
without any of these fields have an empty source. The live mapper computes the
source from the submitted listen (``ingestion/listen_source.py``), and the
backfill computes the same value in SQL from the stored listen.

Installing and backfilling
~~~~~~~~~~~~~~~~~~~~~~~~~~

Opening the event store adds ``listen_source`` to ``listen_stat_events`` if
it is missing, and ``maintain_live_stats`` rebuilds the daily counts, including
``user_listen_source_stats_daily``, which sum listens by user, UTC date and
source as submitted. Listens stored before the column existed have an empty
source, so they count as ``Unknown``. To give them their source, run the
:doc:`backfill <clickhouse-ingestion>` again. A backfilled copy never replaces
a live listen, so run it for the partitions that need it and then run
``maintain_live_stats`` and request a full refresh of the stat.

Normalizing sources
~~~~~~~~~~~~~~~~~~~

The stats job normalizes sources when it reads the daily counts, so changing
the rules only needs another refresh:

* Music service domains and URLs are shown by the service's name, using the
  domains listed in the submission docs. Subdomains match their service,
  for example ``open.spotify.com`` is ``Spotify``. The most specific domain
  wins, so ``music.youtube.com`` stays ``YouTube Music``.
* Those names match regardless of case, so ``spotify`` is also ``Spotify``.
* ``listenbrainz web`` is ``Added manually``.
* An empty source is ``Unknown``.
* Other sources are grouped regardless of case and shown with their most
  frequent spelling.

Each user's report lists ``source`` and ``listen_count`` pairs, largest
first. Sources beyond the 24 largest are summed as ``Other``, so the counts
add up to the user's listens in the range. Ranges use the same boundaries as
:doc:`daily activity <clickhouse-activity>`.

Serving stats
~~~~~~~~~~~~~

Spark does not compute this stat, so ``/1/stats/user/<user_name>/listen-sources``
always reads the ClickHouse-generated CouchDB documents, whatever the value of
``prefer_clickhouse_stats``. It returns no content until the first refresh.
