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

# consul-template configs, uwsgi configs and crontabs. docker/services-rootfs
# mirrors the paths these files take in the image, so a single COPY installs
# all of them. Copy into /etc/ rather than / so that /etc keeps the base
# image's mode instead of taking the source directory's.
COPY ./docker/services-rootfs/etc/ /etc/

# runit services, one directory per service with its run and finish scripts.
# These get their own COPY because /etc/service is a symlink in the base image
# and copying a tree through a symlinked directory fails.
COPY ./docker/runit-services/ /etc/service/

# Keep the per-service setup to these COPYs and one RUN: every instruction adds
# an image layer, and an image over 125 layers fails to pull with
# "max depth exceeded".
#
# Every runit service (ours and the base image's cron and sshd) gets a `down`
# file, preventing it from starting. rc.local removes the down file for the
# specific service we want to run in a container.
# http://smarden.org/runit/runsv.8.html
RUN for service in /etc/service/*/; do touch "${service}down"; done

COPY ./docker/rc.local /etc/rc.local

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
