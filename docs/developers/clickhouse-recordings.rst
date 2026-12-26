User top recordings
===================

To refresh the previous month's rankings, run ``python manage.py clickhouse recordings --range month``.
Omit ``--range`` to refresh all nine ranges. The UTC boundaries follow
:doc:`clickhouse-artists`.

Recordings are grouped by the submitted track, artist and release names,
recording and release MBIDs, and ordered artist MBIDs. Names are compared
case-insensitively. The same recording on two different releases has a
separate count for each release. Listens without a release still count.

Daily recording counts
----------------------

``user_recording_stats_daily_live`` has five columns.

.. code-block:: sql

   user_id          UInt32,
   day              Date,
   recording_id     UInt128,
   release_group_id Tuple(Bool, UUID),
   listen_count     Int64

``recording_id`` hashes the exact submitted track, artist and release names,
recording and release MBIDs, and ordered artist MBIDs. ``recording_metadata_live``
stores those fields by ID. Daily counts therefore distinguish releases and
preserve the submitted spelling of each name.

``release_group_id`` uses the same mapping and fallback hash as
:doc:`clickhouse-release-groups`. An untitled, unmapped release uses an empty
title in the hash so the recording still counts.

For each range the worker displays the lexicographically smallest remaining
combination of track, artist and release names.
It ranks recordings by listen count, breaking ties by track title, recording
MBID, artist name, artist MBIDs, release title and release MBID in descending
order. Each document contains the total and up to 1,000 recordings. As in
Spark, ranked entries with an empty artist name are dropped from both.

When a day is counted, the recording labels also store the ordered artist
credits from ``recording_artist_cache`` and the cover art from
``release_metadata_cache``. If either cache is missing, its fields are null.
After ``python manage.py clickhouse update_metadata_cache``, those fields change
for the days counted from then on.
