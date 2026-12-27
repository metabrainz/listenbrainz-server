Introduction
============

This project provides three related components:

1. Artist credit recording mapping which chooses the earliest digital releases from MusicBrainz and then creates
a table with the first instance of any (artist_credit, recording_name) and maps it to the MBIDs from which it
originated. This index is useful for resolving ListenBrainz listens where we may only have an artist name and
a recording name onto sane MusicBrainz release that would be a reasonable choice for what users might expect.

2. The same mapping as above, but focused on having the very first release of any given (artist_credit, recording_name)
so that it can be used to find the first release year of that pair.

3. A typesense index that takes the data from #1 and generates an index that can be used to quickly and fuzzily
look up data from the table in #1. This index will serve as the official "MusicBrainz mapping".

Creating mappings and running tests
-----------------------------------

You will need to have a copy of [musicbrainz-docker](https://github.com/metabrainz/musicbrainz-docker)
installed and running in order to run these commands.


To build the docker image for the mapping tools:

```
cp config.py.sample config.py
./build.sh
```

config.py may need tweaking, depending on your setup. Then to access the manage.py command that is used to
invoke the various functions, do:

```docker run --rm -it --network musicbrainz-docker_default metabrainz/mbid-mapping python3 manage.py```

To create the MusicBrainz MBID mapping run:

```manage.py mbid-mapping```

To create the MusicBrainz year mapping run:

```manage.py year-mapping```


Creating a typesense index for searching the mapping
----------------------------------------------------

If you plan to create a typesense index, you'll need typesense installed. First set an API KEY in config.py,
then run:

```
docker run -p 8108:8108 -d -v listenbrainz-typesense:/data --name=listenbrainz-typesense --network=musicbrainz-docker_default typesense/typesense:0.19.0 --data-dir /data --api-key=<the api key>
```

To create the typesense index:

```manage.py build-index```

To test searching the index:

```manage.py search sun shines tv```

To run the mapping tests:

```manage.py test-mapping```

Testing a late release link
---------------------------

The regression test uses two fresh PostgreSQL databases on loopback. It
controls the clock, so the test takes seconds even though the example spans
two cache updates. No MusicBrainz dump or running cron service is needed.

Use a disposable local cluster with your usual PostgreSQL test credentials.
Run the following from `mbid_mapping/` with the mapper dependencies installed
and a local `config.py`. The test creates its own source tables and expects
empty databases. Use a fresh cluster for each run.

```bash
export PGHOST=127.0.0.1 PGPORT=55432 PGTZ=UTC TZ=UTC
createdb lb2130_source_test
createdb listenbrainz_listens_test
for part in schemas types tables primary_keys views indexes; do
    psql -X -v ON_ERROR_STOP=1 -d listenbrainz_listens_test \
        -f "../admin/listens/create_${part}.sql" || break
done
LB2130_PORT="$PGPORT" python -m unittest -v mapping.mapping_test.test_release_race
```

The control track already has a release when the first update runs. The
other seven tracks should pick up the same album and cover art after the
mapper publishes their links, without a second edit to the album.
