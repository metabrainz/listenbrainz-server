User top release groups
=======================

Run ``python manage.py clickhouse release_groups --range month`` to refresh
per-user top release groups. Omit ``--range`` to refresh all nine ranges.
The worker uses the same UTC calendar boundaries as :doc:`clickhouse-artists`.

Editions of the same MusicBrainz release group count together. The group's
title, ordered artist credits and cover art come from MusicBrainz. If either
the release or its group is missing from the caches, the worker groups listens
by the case-insensitive submitted release title and artist name, along with
the ordered artist MBIDs. These entries have a null release group MBID.
Listens with a missing or empty resolved title are excluded.

Each document contains the total number of distinct groups in the range
and up to 1,000 groups ordered by listen count. Ties use descending title,
group MBID, artist name and artist MBIDs.

Daily counts
------------

``user_release_group_stats_daily_live`` stores counts by user, UTC day and
group key. ``release_group_metadata_live`` stores the display fields for each
key. Each recount resolves groups with the release and group caches at that
time; with empty caches, listens use their submitted metadata. Queue
``python manage.py clickhouse update_metadata_cache`` before the first
maintenance run. Days counted before a later cache update keep their earlier
groups until they change again.
