ARG PYTHON_BASE_IMAGE_VERSION=3.13-20261022
ARG NODE_VERSION=22.23.4-alpine
FROM docker.io/metabrainz/python:$PYTHON_BASE_IMAGE_VERSION AS listenbrainz-base

ARG PYTHON_BASE_IMAGE_VERSION

LABEL org.label-schema.vcs-url="https://github.com/metabrainz/listenbrainz-server.git" \
    org.label-schema.vcs-ref="" \
    org.label-schema.schema-version="1.0.0-rc1" \
    org.label-schema.vendor="MetaBrainz Foundation" \
    org.label-schema.name="ListenBrainz" \
    org.metabrainz.based-on-image="metabrainz/python:$PYTHON_BASE_IMAGE_VERSION"

ENV DOCKERIZE_VERSION=v0.6.1
RUN wget https://github.com/jwilder/dockerize/releases/download/$DOCKERIZE_VERSION/dockerize-linux-amd64-$DOCKERIZE_VERSION.tar.gz \
    && tar -C /usr/local/bin -xzvf dockerize-linux-amd64-$DOCKERIZE_VERSION.tar.gz

ENV SENTRY_CLI_VERSION=1.63.1
RUN wget -O /usr/local/bin/sentry-cli https://downloads.sentry-cdn.com/sentry-cli/$SENTRY_CLI_VERSION/sentry-cli-Linux-x86_64 \
    && chmod +x /usr/local/bin/sentry-cli

ENV SENTRY_SERVICE_ERROR_ENVIRONMENT=listenbrainz

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        git \
        libffi-dev \
        libpq-dev \
        libssl-dev \
        xz-utils \
        redis-tools \
        rsync \
        uuid \
        zstd \
    && rm -rf /var/lib/apt/lists/*

# PostgreSQL client
RUN curl https://www.postgresql.org/media/keys/ACCC4CF8.asc | apt-key add -
ENV PG_MAJOR=14
RUN echo "deb http://apt.postgresql.org/pub/repos/apt/ $(lsb_release -cs)-pgdg main" $PG_MAJOR >/etc/apt/sources.list.d/pgdg.list
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-$PG_MAJOR \
    && rm -rf /var/lib/apt/lists/*

# While WORKDIR will create a directory if it doesn't already exist, we do it explicitly here
# so that we know what user it is created as: https://github.com/moby/moby/issues/36677
RUN mkdir -p /code/listenbrainz /static

WORKDIR /code/listenbrainz
RUN pip3 install --no-cache-dir --no-deps --upgrade "pip @ https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
COPY requirements.txt /code/listenbrainz/
RUN pip3 install --no-cache-dir -r requirements.txt


############################################
# NOTE: The development image starts here. #
############################################
FROM listenbrainz-base AS listenbrainz-dev
COPY requirements_development.txt /code/listenbrainz
RUN pip3 install --no-cache-dir -r requirements_development.txt
RUN mkdir /code/listenbrainz/docs
COPY ./docs/requirements.txt /code/listenbrainz/docs
RUN pip3 install --no-cache-dir -r ./docs/requirements.txt
COPY . /code/listenbrainz


#####################################################################################################
# NOTE: The javascript files are continously watched and compiled using this image in developement. #
#####################################################################################################
FROM docker.io/library/node:$NODE_VERSION AS listenbrainz-frontend-dev

ARG NODE_VERSION

LABEL org.label-schema.vcs-url="https://github.com/metabrainz/listenbrainz-server.git" \
    org.label-schema.schema-version="1.0.0-rc1" \
    org.label-schema.vendor="MetaBrainz Foundation" \
    org.label-schema.name="ListenBrainz Static Builder" \
    org.metabrainz.based-on-image="node:$NODE_VERSION"

RUN mkdir /code
WORKDIR /code

COPY package.json package-lock.json /code/
RUN npm ci

COPY webpack.config.js babel.config.js jest.config.js tsconfig.json .eslintrc.js .stylelintrc.js /code/


#########################################################################
# NOTE: The javascript files for production are compiled in this image. #
#########################################################################
FROM listenbrainz-frontend-dev AS listenbrainz-frontend-prod

# Compile front-end (static) files
COPY ./frontend /code/frontend
RUN npm run build:prod


###########################################
# NOTE: The production image starts here. #
###########################################
FROM listenbrainz-base AS listenbrainz-prod

# Create directories for cron logs and dumps
# /mnt/dumps: Temporary working space for dumps
# /mnt/backup: Non-full public dump backups
# /mnt/ftp: Temporary dump staging and small FTP-retention markers
RUN mkdir /logs /mnt/dumps /mnt/backup /mnt/ftp

COPY ./docker/run-lb-command /usr/local/bin
COPY ./docker/lb-startup-common.sh /etc

# runit service files
# All services are created with a `down` file, preventing them from starting
# rc.local removes the down file for the specific service we want to run in a container
# http://smarden.org/runit/runsv.8.html

# cron
COPY ./docker/services/cron/consul-template-cron-config.conf /etc/consul-template-cron-config.conf
COPY ./docker/services/cron/cron-config.service /etc/service/cron-config/run
RUN touch /etc/service/cron/down
RUN touch /etc/service/cron-config/down

# API Compat (last.fm) server
COPY ./docker/services/api_compat/uwsgi-api-compat.ini /etc/uwsgi/uwsgi-api-compat.ini
COPY ./docker/services/api_compat/consul-template-api-compat.conf /etc/consul-template-api-compat.conf
COPY ./docker/services/api_compat/api_compat.service /etc/service/api_compat/run
COPY ./docker/services/api_compat/api_compat.finish /etc/service/api_compat/finish
RUN touch /etc/service/api_compat/down

# Websockets server
COPY ./docker/services/websockets/consul-template-websockets.conf /etc/consul-template-websockets.conf
COPY ./docker/services/websockets/websockets.service /etc/service/websockets/run
COPY ./docker/services/websockets/websockets.finish /etc/service/websockets/finish
RUN touch /etc/service/websockets/down

# Labs API
COPY ./docker/services/labs_api/uwsgi-labs-api.ini /etc/uwsgi/uwsgi-labs-api.ini
COPY ./docker/services/labs_api/consul-template-labs-api.conf /etc/consul-template-labs-api.conf
COPY ./docker/services/labs_api/labs_api.service /etc/service/labs_api/run
COPY ./docker/services/labs_api/labs_api.finish /etc/service/labs_api/finish
RUN touch /etc/service/labs_api/down

# Spark reader
COPY ./docker/services/spark_reader/consul-template-spark-reader.conf /etc/consul-template-spark-reader.conf
COPY ./docker/services/spark_reader/spark_reader.service /etc/service/spark_reader/run
COPY ./docker/services/spark_reader/spark_reader.finish /etc/service/spark_reader/finish
RUN touch /etc/service/spark_reader/down

# ClickHouse result consumer
COPY ./docker/services/clickhouse_result_consumer/consul-template-clickhouse-result-consumer.conf /etc/consul-template-clickhouse-result-consumer.conf
COPY ./docker/services/clickhouse_result_consumer/clickhouse_result_consumer.service /etc/service/clickhouse_result_consumer/run
COPY ./docker/services/clickhouse_result_consumer/clickhouse_result_consumer.finish /etc/service/clickhouse_result_consumer/finish
RUN touch /etc/service/clickhouse_result_consumer/down

# listen-outbox
COPY ./docker/services/listen_outbox/consul-template-listen-outbox.conf /etc/consul-template-listen-outbox.conf
COPY ./docker/services/listen_outbox/listen_outbox.service /etc/service/listen_outbox/run
COPY ./docker/services/listen_outbox/listen_outbox.finish /etc/service/listen_outbox/finish
RUN touch /etc/service/listen_outbox/down

# ClickHouse query worker
COPY ./docker/services/clickhouse_query_worker/consul-template-clickhouse-query-worker.conf /etc/consul-template-clickhouse-query-worker.conf
COPY ./docker/services/clickhouse_query_worker/clickhouse_query_worker.service /etc/service/clickhouse_query_worker/run
COPY ./docker/services/clickhouse_query_worker/clickhouse_query_worker.finish /etc/service/clickhouse_query_worker/finish
RUN touch /etc/service/clickhouse_query_worker/down

# Spotify reader
COPY ./docker/services/spotify_reader/consul-template-spotify-reader.conf /etc/consul-template-spotify-reader.conf
COPY ./docker/services/spotify_reader/spotify_reader.service /etc/service/spotify_reader/run
COPY ./docker/services/spotify_reader/spotify_reader.finish /etc/service/spotify_reader/finish
RUN touch /etc/service/spotify_reader/down

# Last.fm importer
COPY ./docker/services/lastfm_importer/consul-template-lastfm-importer.conf /etc/consul-template-lastfm-importer.conf
COPY ./docker/services/lastfm_importer/lastfm_importer.service /etc/service/lastfm_importer/run
COPY ./docker/services/lastfm_importer/lastfm_importer.finish /etc/service/lastfm_importer/finish
RUN touch /etc/service/lastfm_importer/down

# Libre.fm importer
COPY ./docker/services/librefm_importer/consul-template-librefm-importer.conf /etc/consul-template-librefm-importer.conf
COPY ./docker/services/librefm_importer/librefm_importer.service /etc/service/librefm_importer/run
COPY ./docker/services/librefm_importer/librefm_importer.finish /etc/service/librefm_importer/finish
RUN touch /etc/service/librefm_importer/down

# Listen writer
COPY ./docker/services/listen_writer/consul-template-listen-writer.conf /etc/consul-template-listen-writer.conf
COPY ./docker/services/listen_writer/listen_writer.service /etc/service/listen_writer/run
COPY ./docker/services/listen_writer/listen_writer.finish /etc/service/listen_writer/finish
RUN touch /etc/service/listen_writer/down

# Background tasks
COPY ./docker/services/background_tasks/consul-template-background-tasks.conf /etc/consul-template-background-tasks.conf
COPY ./docker/services/background_tasks/background_tasks.service /etc/service/background_tasks/run
COPY ./docker/services/background_tasks/background_tasks.finish /etc/service/background_tasks/finish
RUN touch /etc/service/background_tasks/down

# MBID-mapping writer
COPY ./docker/services/mbid_mapping_writer/consul-template-mbid-mapping-writer.conf /etc/consul-template-mbid-mapping-writer.conf
COPY ./docker/services/mbid_mapping_writer/mbid_mapping_writer.service /etc/service/mbid_mapping_writer/run
COPY ./docker/services/mbid_mapping_writer/mbid_mapping_writer.finish /etc/service/mbid_mapping_writer/finish
RUN touch /etc/service/mbid_mapping_writer/down

# Spotify Metadata Cache
COPY ./docker/services/spotify_metadata_cache/consul-template-spotify-metadata-cache.conf /etc/consul-template-spotify-metadata-cache.conf
COPY ./docker/services/spotify_metadata_cache/spotify_metadata_cache.service /etc/service/spotify_metadata_cache/run
COPY ./docker/services/spotify_metadata_cache/spotify_metadata_cache.finish /etc/service/spotify_metadata_cache/finish
RUN touch /etc/service/spotify_metadata_cache/down

# Apple Metadata Cache
COPY ./docker/services/apple_metadata_cache/consul-template-apple-metadata-cache.conf /etc/consul-template-apple-metadata-cache.conf
COPY ./docker/services/apple_metadata_cache/apple_metadata_cache.service /etc/service/apple_metadata_cache/run
COPY ./docker/services/apple_metadata_cache/apple_metadata_cache.finish /etc/service/apple_metadata_cache/finish
RUN touch /etc/service/apple_metadata_cache/down

# Soundcloud Metadata Cache
COPY ./docker/services/soundcloud_metadata_cache/consul-template-soundcloud-metadata-cache.conf /etc/consul-template-soundcloud-metadata-cache.conf
COPY ./docker/services/soundcloud_metadata_cache/soundcloud_metadata_cache.service /etc/service/soundcloud_metadata_cache/run
COPY ./docker/services/soundcloud_metadata_cache/soundcloud_metadata_cache.finish /etc/service/soundcloud_metadata_cache/finish
RUN touch /etc/service/soundcloud_metadata_cache/down

# Internet Archive Metadata Cache
COPY ./docker/services/internetarchive_metadata_cache/consul-template-internetarchive-metadata-cache.conf /etc/consul-template-internetarchive-metadata-cache.conf
COPY ./docker/services/internetarchive_metadata_cache/internetarchive_metadata_cache.service /etc/service/internetarchive_metadata_cache/run
COPY ./docker/services/internetarchive_metadata_cache/internetarchive_metadata_cache.finish /etc/service/internetarchive_metadata_cache/finish
RUN touch /etc/service/internetarchive_metadata_cache/down

# uwsgi (website)
COPY ./docker/services/uwsgi/uwsgi.ini.ctmpl /etc/uwsgi/uwsgi.ini.ctmpl
COPY ./docker/services/uwsgi/consul-template-uwsgi.conf /etc/consul-template-uwsgi.conf
COPY ./docker/services/uwsgi/uwsgi.service /etc/service/uwsgi/run
COPY ./docker/services/uwsgi/uwsgi.finish /etc/service/uwsgi/finish
RUN touch /etc/service/uwsgi/down

# uwsgi (API)
COPY ./docker/services/uwsgi_api/uwsgi-api.ini.ctmpl /etc/uwsgi/uwsgi-api.ini.ctmpl
COPY ./docker/services/uwsgi_api/consul-template-uwsgi-api.conf /etc/consul-template-uwsgi-api.conf
COPY ./docker/services/uwsgi_api/uwsgi_api.service /etc/service/uwsgi_api/run
COPY ./docker/services/uwsgi_api/uwsgi_api.finish /etc/service/uwsgi_api/finish
RUN touch /etc/service/uwsgi_api/down

COPY ./docker/rc.local /etc/rc.local

# crontabs
RUN mkdir -p /etc/listenbrainz-crontabs
COPY ./docker/services/cron/crontab /etc/listenbrainz-crontabs/crontab
COPY ./docker/services/cron/full-dumps-crontab /etc/listenbrainz-crontabs/full-dumps-crontab
RUN chmod 0644 /etc/listenbrainz-crontabs/*

# copy the compiled js files and statis assets from image to prod
COPY --from=listenbrainz-frontend-prod /code/frontend/robots.txt /static/
COPY --from=listenbrainz-frontend-prod /code/frontend/favicon.ico /static/
COPY --from=listenbrainz-frontend-prod /code/frontend/sound /static/sound
COPY --from=listenbrainz-frontend-prod /code/frontend/fonts /static/fonts
COPY --from=listenbrainz-frontend-prod /code/frontend/img /static/img
COPY --from=listenbrainz-frontend-prod /code/frontend/js/lib /static/js/lib
COPY --from=listenbrainz-frontend-prod /code/frontend/css/static /static/css/static
COPY --from=listenbrainz-frontend-prod /code/frontend/dist /static/dist

# Now install our code, which may change frequently
COPY . /code/listenbrainz/

WORKDIR /code/listenbrainz
# Ensure we use the right files and folders by removing duplicates
RUN rm -rf ./frontend/
RUN rm -f /code/listenbrainz/listenbrainz/config.py /code/listenbrainz/listenbrainz/config.pyc

ARG GIT_COMMIT_SHA
LABEL org.label-schema.vcs-ref=$GIT_COMMIT_SHA
ENV GIT_SHA=${GIT_COMMIT_SHA}
