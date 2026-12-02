Local ClickHouse testing
=======================

Run these commands from the repository root. This workflow copies the local
PostgreSQL listens into ClickHouse using a local full Parquet dump. The normal
``clickhouse import_full_dump`` and ``import_incremental_dump`` commands download
public FTP dumps; they do not import your local user's listens.

One-time setup
--------------

Use the development settings from ``listenbrainz/config.py.sample``. Set
``PREFER_CLICKHOUSE_STATS = True`` in ``listenbrainz/config.py``. Without a local
MusicBrainz replica, set ``MB_DATABASE_URI = ""``. Artist and release-group
fallbacks use submitted names; canonical metadata enrichment requires a replica.

.. code-block:: bash

   ./develop.sh build web
   ./develop.sh --profile clickhouse up -d clickhouse redis rabbitmq couchdb lb_db

For a disposable installation only, these commands **delete the existing local
application users and listens** and create the current schemas. Do not run them
again after importing your test listens. Stop application workers first if they
are already running.

.. code-block:: bash

   ./develop.sh stop web api api_compat timescale_writer background_tasks clickhouse_query_worker clickhouse_result_consumer
   ./develop.sh run --rm --no-deps web python3 manage.py init_db --force
   ./develop.sh run --rm --no-deps web python3 manage.py init_listens_db --force
   ./develop.sh --profile clickhouse up -d web timescale_writer background_tasks clickhouse_query_worker clickhouse_result_consumer
   ./develop.sh exec web python3 manage.py clickhouse init_schema

The website is at http://localhost:8100 and the API at http://localhost:8103.
Create/login to your local user, then import listens. Wait for ingestion to finish
before taking the dump. A fresh schema already includes the applicable SQL
migrations; do not replay all files in ``admin/*/updates`` on it.

Calculate stats after importing listens
--------------------------------------

Stop the query worker so no schema initialization, import or stats job overlaps
the local import. The result consumer can remain running. The helper replaces
**all ClickHouse listens** with the local dump and rebuilds all aggregates; it
does not alter PostgreSQL listens. Repeating this workflow does not double-count.

Before creating the dump, wait for the user import to finish and for RabbitMQ's
``incoming`` queue to have zero ready and unacknowledged messages. Confirm the
stored count matches the expected import. An API submission can finish before
the writer stores the listens. Full dumps exclude listens whose ``created`` time
is later than the snapshot cutoff, even if ingestion finishes during export.
If that happens, generate a new dump, load it, and recalculate stats.

.. code-block:: bash

   ./develop.sh exec rabbitmq rabbitmqctl list_queues name messages_ready messages_unacknowledged
   ./develop.sh exec -T lb_db psql -U postgres -d listenbrainz_listens -c 'SELECT user_id, count(*), max(created) FROM listen GROUP BY user_id'

.. code-block:: bash

   ./develop.sh stop clickhouse_query_worker
   ./develop.sh exec web python3 manage.py dump create_full --no-listen --no-stats --location /tmp/clickhouse-local
   ./develop.sh exec web sh -c 'python3 -m admin.clickhouse_import_local_dump --replace "$(ls -t /tmp/clickhouse-local/*/listenbrainz-spark-dump-*-full.tar | head -n 1)"'
   ./develop.sh start clickhouse_query_worker
   ./develop.sh exec web python3 manage.py clickhouse artists
   ./develop.sh exec web python3 manage.py clickhouse release_groups
   ./develop.sh exec web python3 manage.py clickhouse daily_activity
   ./develop.sh exec web python3 manage.py clickhouse listening_activity

Run the commands in order and stop if any fails. Dump files in the web container's
``/tmp`` disappear when that container is recreated. The helper uses internal
importer functions from this checkout and is for development only. Do not mix
local full dumps with public FTP incremental dumps in the same ClickHouse database.

Omitting ``--range`` calculates all nine ranges. For a faster first check, append
``--range all_time`` to each stats command. Results are asynchronous and stored
in CouchDB. If using a MusicBrainz replica, refresh ``clickhouse
update_metadata_cache`` and wait for it to finish *before* importing the full dump
so that rebuilt aggregates use the new metadata.

Check progress and results
--------------------------

.. code-block:: bash

   ./develop.sh logs --tail 100 clickhouse_query_worker clickhouse_result_consumer
   ./develop.sh exec -T lb_db psql -U postgres -d listenbrainz -c 'SELECT id, query, claimed_at, failed_at FROM clickhouse_query_jobs ORDER BY id'
   ./develop.sh exec -T clickhouse clickhouse-client --user listenbrainz --password listenbrainz --query 'SELECT user_id, count() FROM listens GROUP BY user_id'
   curl -sS -u listenbrainz:listenbrainz http://localhost:5984/_all_dbs
   curl -sS 'http://localhost:8103/1/stats/user/YOUR_USERNAME/daily-activity?range=all_time'

Successful jobs disappear from PostgreSQL, but import/schema handlers can report
errors in their result messages, so also check the logs. Wait for the consumer
to finish writing the CouchDB generation. The daily activity API should return
``payload.source = "clickhouse"``. Missing ClickHouse documents fall back to Spark.

The current ClickHouse implementation covers artists, release groups, daily
activity and listening activity; other stats still use Spark.
