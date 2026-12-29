User top artists
================

Run ``python manage.py clickhouse artists --range month`` to refresh per-user
top artists. The worker reads counts from ``user_artist_stats_daily_live``.
The job's start time in UTC sets the calendar ranges.
On February 1, ``month`` covers January and ``this_month`` covers February,
even if no listens of February have been counted yet. Each range includes
its start and excludes its end. Ongoing rankings count listens through the
current UTC day. All-time rankings end at the following midnight UTC.

Each artist in a credit receives one count per occurrence. A missing or empty
credit list contributes one listen with a null artist MBID. Groups are keyed
by MBID and case-insensitive display name, using the submitted credit when
the canonical name is null. Empty names are discarded after ranking, matching
Spark's adjustment to the total count. Each document retains up to 1,000
artists. Ties use descending display name and MBID, including at the cutoff.

ClickHouse stores artist credits as ``Array(UUID)``. Uppercase and
lowercase spellings of the same MBID group together and use the same
MusicBrainz lookup. Individual array elements must be valid UUIDs. A stored
all-zero UUID remains distinct from the null MBID produced by an empty list.

Daily artist counts
-------------------

The maintenance job counts the surviving listens by user, UTC day and artist ID.
The separate ``artist_metadata_live`` table stores the MBID and display name for
each artist ID. Unmapped artists use the lexicographically smallest submitted
spelling seen across all users.
The stats worker uses these names to order artists tied at the cutoff.

For a known MBID, ``artist_id`` is the integer ``musicbrainz.artist.id``.
The lookup includes artists whose area has no country match, so their
canonical names are available even when Spark's artist country cache omits them.
For other credits, ClickHouse hashes the MBID and lowercase submitted name
into a UInt128 with its high bit set. This keeps generated IDs stable across
recounts and separate from MusicBrainz IDs.

Updating MusicBrainz metadata
-----------------------------

Run ``python manage.py clickhouse update_metadata_cache`` to populate
``artist_metadata_cache`` from MusicBrainz. Each recount resolves artist IDs
with the cache at that time. If the cache is absent or empty, artist counts use
the submitted names and generated IDs. Queue the metadata update before the
first maintenance run to use MusicBrainz IDs from the start. Days counted before
a later update keep their earlier IDs until they change again.
