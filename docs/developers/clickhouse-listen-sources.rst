Listen sources
==============

Run ``python manage.py clickhouse listen_sources --range month`` to refresh
how many listens each user played with each music service or program.

Source of a listen
~~~~~~~~~~~~~~~~~~

The Spark listen dumps include a ``listen_source`` column. It holds the first
of these ``additional_info`` fields that a listen has, with surrounding
whitespace removed and at most 100 characters kept:

#. ``music_service``
#. ``music_service_name``
#. ``listening_from``
#. ``media_player``
#. ``submission_client``

A music service says more about where a listen was played than the program
that played it, which says more than the client that submitted it. Listens
without any of these fields have an empty source.

Adding the column
~~~~~~~~~~~~~~~~~

``python manage.py clickhouse init_schema`` adds ``listen_source`` to the
``listens`` table and builds ``user_listen_source_stats_daily``, which sums
listens by user, UTC date and source as submitted. Listens imported before
the column existed have an empty source until the next full dump import
replaces them.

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
