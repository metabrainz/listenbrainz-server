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

When MusicBrainz merges two recordings
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

A listener can link a track correctly and still lose the album cover after a
MusicBrainz merge. The listen still points to the old recording, and a cache
entry for that ID may still exist even though it has no release information.

The daily mapper copies MusicBrainz recording redirects into
``mapping.recording_mbid_redirect`` in the listens database. When reading a
listen, the PostgreSQL store first picks the recording using the usual
mapping preferences. It then follows the redirect before looking up the
release and artwork. The original listen and the listener's choice stay intact.

For an existing installation, apply
``admin/listens/updates/2026-12-27-recording-mbid-redirect.sql`` to the listens
database before deploying the updated reader. The next canonical rebuild
fills the table. Until then, lookups work as they did before.

To check a merge, look up the old MBID in the listens database. For example,
this query follows the recording for “Cross the Tracks” in
`LB-2130 <https://tickets.metabrainz.org/browse/LB-2130>`_.

.. code-block:: sql

    SELECT redirect.new_mbid, cache.release_mbid
      FROM mapping.recording_mbid_redirect redirect
      LEFT JOIN mapping.mb_metadata_cache cache
        ON cache.recording_mbid = redirect.new_mbid
     WHERE redirect.old_mbid = '44e7f9c7-f132-4cc0-8b1c-ed5ecc7c790f';

If the new MBID appears but the release is still missing, check the metadata
for the new recording before asking the listener to link the track again.
