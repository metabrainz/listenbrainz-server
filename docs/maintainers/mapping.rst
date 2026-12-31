MBID Mapping
============

For a background on how the mapping works, see :ref:`developers-mapping`


Containers
^^^^^^^^^^

The mapping tools run in two containers:

 * ``mbid-mapping-writer-prod``: Populates the ``mbid_mapping`` table for new listens. Built from the 
    main ListenBrainz dockerfile.

 * ``mbid-mapping``: Periodically generates the MBID Mapping supplemental tables, typesense index,
    and huesound index. Built from ``listenbrainz/mbid_mapping/Dockerfile``


Data sources
^^^^^^^^^^^^

In the production environment, the ``mbid-mapping`` container reads from the MB replica on aretha.


When a recording gains a release between cache updates
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Suppose MusicBrainz adds a recording to an album at 01:00. At 04:00 the
cache worker sees the edit, but the daily mapper hasn't linked the recording
to the album yet. At 05:00 the mapper publishes the link. By 08:00 the edit
is older than the last cache update, so a timestamp check alone would miss it.

The mapper compares the previous and new recording-to-release links before
swapping tables. It publishes the changed recording IDs in
``mapping.pending_release_changes`` in the same transaction as the new links.
This covers a first release, a switch to another release and a removed link.

The incremental worker reads these IDs in batches, even on a run with no
new MusicBrainz edits. It saves the metadata before removing the corresponding
queue entries. If the worker stops between those steps, the next run can
safely refresh the same recordings again.

To check for pending work, run this query on the MusicBrainz side of the mapper
after a canonical rebuild and again after the next cache update.

.. code-block:: sql

    SELECT count(*) AS pending_changes, min(change_id) AS oldest_change
      FROM mapping.pending_release_changes;

The first rebuild with this code creates the queue. An empty queue means
there are no pending changes. If a recording was already stale before rollout
and its release link hasn't changed, it still needs a one-time metadata
refresh or the next full cache rebuild.


Debugging lookups
^^^^^^^^^^^^^^^^^

If a listen isn't showing up as mapped on ListenBrainz, one of the following might be true:

* The item wasn't in musicbrainz at the time that the lookup was made
* There is a bug in the mapping algorithm

If the recording doesn't exist in MusicBrainz during mapping, a row will be added to the ``mbid_mapping`` table
with the MSID and a ``match_type`` of ``no_match``. Currently no_match values aren't looked up again automatically.

The MBID mapping explain tool is `no longer publicly available <https://blog.metabrainz.org/2025/12/11/we-cant-have-nice-things-because-of-ai-scrapers/>`_.

If no data is returned or an incorrect match is being returned, this should be reported to us, by adding a comment
to `LB-1036 <https://tickets.metabrainz.org/browse/LB-1036>`_.

In this case you can retrigger a lookup by setting the ``mbid_mapping.last_updated`` field to '1970-01-01 00:00:00' (the unix epoch). 
The mapper will pick up these items and put them on the queue again.

.. code:: sql

    UPDATE mbid_mapping SET last_updated = 'epoch' WHERE recording_msid = '00000737-3a59-4499-b30a-31fe2464555d';
    UPDATE mbid_mapping SET last_updated = 'epoch' WHERE match_type = 'no_match' AND last_updated = now() - interval '1 day';

In the LB production environment these items will be picked up and re-processed once a day.
