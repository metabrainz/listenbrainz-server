BEGIN;

CREATE TABLE "user" (
  id                    SERIAL,
  created               TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  musicbrainz_id        VARCHAR NOT NULL,
  auth_token            VARCHAR,
  last_login            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT TIMESTAMP 'epoch',
  latest_import         TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT TIMESTAMP 'epoch',
  gdpr_agreed           TIMESTAMP WITH TIME ZONE,
  musicbrainz_row_id    INTEGER NOT NULL,
  login_id              TEXT NOT NULL DEFAULT gen_random_uuid()::text,
  email                 TEXT,
  is_paused             BOOLEAN NOT NULL DEFAULT FALSE
);
ALTER TABLE "user" ADD CONSTRAINT user_musicbrainz_id_key UNIQUE (musicbrainz_id);
ALTER TABLE "user" ADD CONSTRAINT user_musicbrainz_row_id_key UNIQUE (musicbrainz_row_id);
ALTER TABLE "user" ADD CONSTRAINT user_login_id_key UNIQUE (login_id);

CREATE TABLE reported_users (
    id                  SERIAL,
    reporter_user_id    INTEGER NOT NULL, -- FK to "user".id of the user who reported
    reported_user_id    INTEGER NOT NULL, -- FK to "user".id of the user who was reported
    reported_at         TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    reason              TEXT
);

CREATE TABLE api_compat.session (
    id        SERIAL,
    user_id   INTEGER NOT NULL, -- FK to "user".id
    sid       VARCHAR NOT NULL,
    api_key   VARCHAR NOT NULL,
    ts        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE api_compat.session ADD CONSTRAINT session_sid_uniq UNIQUE (sid);

CREATE TABLE api_compat.token (
     id               SERIAL,
     user_id          INTEGER, -- FK to "user".id
     token            TEXT NOT NULL,
     api_key          VARCHAR NOT NULL,
     ts               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE api_compat.token ADD CONSTRAINT token_api_key_uniq UNIQUE (api_key);
ALTER TABLE api_compat.token ADD CONSTRAINT token_token_uniq UNIQUE (token);

CREATE TABLE data_dump (
  id          SERIAL,
  created     TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
  dump_type   data_dump_type_type
);

CREATE TABLE statistics_generation (
  stats_type    TEXT PRIMARY KEY,
  last_updated  TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE missing_musicbrainz_data (
    id              SERIAL, -- PK
    user_id         INTEGER NOT NULL, --FK to "user".id
    data            JSONB NOT NULL,
    source          MB_MISSING_DATA_SOURCE_ENUM NOT NULL,
    created         TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL
);
ALTER TABLE missing_musicbrainz_data ADD CONSTRAINT user_id_unique UNIQUE (user_id);

CREATE TABLE recommendation.cf_recording (
  id                  SERIAL, -- PK
  user_id             INTEGER NOT NULL, --FK to "user".id
  recording_mbid      JSONB NOT NULL,
  created             TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL
);
ALTER TABLE recommendation.cf_recording ADD CONSTRAINT user_id_unique UNIQUE (user_id);

CREATE TABLE recommendation.recommender (
  id                  SERIAL, --PK
  user_id             INTEGER NOT NULL, --FK to "user".id, denotes user who wrote software for this recommender.
  repository          TEXT NOT NULL,
  name                TEXT NOT NULL,
  created             TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL
);

CREATE TABLE recommendation.recommender_session (
  id                  SERIAL, --PK
  recommender_id      INTEGER NOT NULL, --FK to recommendation.recommender.id
  user_id             INTEGER NOT NULL, --FK to "user".id, user for whom the recommendations are generated.
  created             TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL,
  data                JSONB
);

CREATE TABLE recommendation.recording_session (
  last_used           TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL,
  recording_msid      UUID NOT NULL,
  session_id          INTEGER NOT NULL --FK to recommendation.recommender_session.id
);

CREATE TABLE recommendation.similar_user (
  user_id         INTEGER NOT NULL, -- FK to "user".id
  similar_users   JSONB,
  last_updated    TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE user_timeline_event (
  id                    SERIAL, -- PK
  user_id               INTEGER, -- FK to "user"
  event_type            user_timeline_event_type_enum,
  metadata              JSONB,
  created               TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL
);

CREATE TABLE hide_user_timeline_event (
    id           SERIAL NOT NULL,  --PK
    user_id      INTEGER NOT NULL, --FK to "user"
    event_type   hide_user_timeline_event_type_enum NOT NULL,
    event_id     INTEGER NOT NULL, --Row ID of recommendation or pin
    created      TIMESTAMP WITH TIME ZONE DEFAULT NOW() NOT NULL
);

CREATE TABLE external_service_oauth (
    id                      SERIAL,  -- PK
    user_id                 INTEGER NOT NULL,  -- FK to "user".id
    external_user_id        TEXT,
    service                 external_service_oauth_type NOT NULL,
    access_token            TEXT,
    refresh_token           TEXT,
    token_expires           TIMESTAMP WITH TIME ZONE,
    refresh_token_expires   TIMESTAMP WITH TIME ZONE,
    refresh_token_expiry_last_notified TIMESTAMP WITH TIME ZONE,
    last_updated            TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    scopes                  TEXT[]
);

CREATE TABLE listens_importer (
    id                          SERIAL,  -- PK
    external_service_oauth_id   INTEGER, -- FK to external_service_oauth.id
    user_id                     INTEGER NOT NULL,  -- FK to "user".id
    service                     external_service_oauth_type NOT NULL,
    last_updated                TIMESTAMP WITH TIME ZONE,
    latest_listened_at          TIMESTAMP WITH TIME ZONE,
    status                      JSONB,
    error                       JSONB,   -- {message: text, retry: boolean}
    claimed_at                  TIMESTAMP WITH TIME ZONE
);

CREATE TABLE recommendation_feedback (
    id                      SERIAL, -- PK
    user_id                 INTEGER NOT NULL, -- FK to "user".id
    recording_mbid          UUID NOT NULL,
    rating                  recommendation_feedback_type_enum NOT NULL,
    created                 TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE recording_feedback (
    id                      SERIAL, -- PK
    user_id                 INTEGER NOT NULL, -- FK to "user".id
    recording_msid          UUID,
    recording_mbid          UUID,
    score                   SMALLINT NOT NULL,
    created                 TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

ALTER TABLE recording_feedback
    ADD CONSTRAINT feedback_recording_msid_or_recording_mbid_check
    CHECK ( recording_msid IS NOT NULL OR recording_mbid IS NOT NULL );

CREATE TABLE release_color (
    id                      SERIAL, -- PK
    caa_id                  BIGINT NOT NULL,
    release_mbid            UUID NOT NULL,
    red                     SMALLINT NOT NULL,
    green                   SMALLINT NOT NULL,
    blue                    SMALLINT NOT NULL,
    color                   CUBE,
    last_updated            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    year                    INTEGER DEFAULT NULL
);

CREATE TABLE user_relationship (
    -- relationships go from 0 to 1
    -- for example, if relationship type is "follow", then user_0 follows user_1
    user_0              INTEGER NOT NULL, -- FK to "user".id
    user_1              INTEGER NOT NULL, -- FK to "user".id
    relationship_type   user_relationship_enum NOT NULL,
    created             TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE pinned_recording (
    id                      SERIAL, -- PK
    user_id                 INTEGER NOT NULL, -- FK to "user".id
    recording_msid          UUID,
    recording_mbid          UUID,
    blurb_content           TEXT,
    pinned_until            TIMESTAMP WITH TIME ZONE NOT NULL,
    created                 TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

ALTER TABLE pinned_recording
    ADD CONSTRAINT pinned_rec_recording_msid_or_recording_mbid_check
    CHECK ( recording_msid IS NOT NULL OR recording_mbid IS NOT NULL );

CREATE TABLE user_setting (
    id                     SERIAL, --PK
    user_id                INTEGER NOT NULL, --FK to "user".id
    timezone_name          TEXT,
    troi                   JSONB, -- troi related prefs
    brainzplayer           JSONB, -- brainzplayer related prefs
    flair                  JSONB
);

ALTER TABLE user_setting
    ADD CONSTRAINT user_setting_timezone_name_check
    CHECK ( timezone_name IS NULL OR now() AT TIME ZONE timezone_name IS NOT NULL );

CREATE TABLE recommendation.do_not_recommend (
    id              INTEGER GENERATED BY DEFAULT AS IDENTITY NOT NULL,
    user_id         INTEGER NOT NULL,
    entity          do_not_recommend_entity_type NOT NULL,
    entity_mbid     UUID NOT NULL,
    until           TIMESTAMP WITH TIME ZONE,
    created         TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE clickhouse_query_jobs (
    id              INTEGER GENERATED BY DEFAULT AS IDENTITY NOT NULL,
    query           TEXT NOT NULL,
    params          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created         TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    claimed_at      TIMESTAMP WITH TIME ZONE,
    failed_at       TIMESTAMP WITH TIME ZONE
);

CREATE TABLE background_tasks (
    id              INTEGER GENERATED BY DEFAULT AS IDENTITY NOT NULL,
    user_id         INTEGER NOT NULL,
    task            background_tasks_type NOT NULL,
    created         TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    metadata        JSONB,
    claimed_at      TIMESTAMP WITH TIME ZONE,
    due_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    attempts        INTEGER NOT NULL DEFAULT 0,
    failed_at       TIMESTAMP WITH TIME ZONE,
    last_error      TEXT
);

CREATE TABLE user_data_export (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    user_id             INTEGER NOT NULL,
    type                user_data_export_type_type NOT NULL,
    status              user_data_export_status_type NOT NULL,
    progress            TEXT,
    filename            TEXT,
    start_time          BIGINT,
    end_time            BIGINT,
    available_until     TIMESTAMPTZ,
    created             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE user_data_import (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    user_id             INTEGER NOT NULL,
    service             user_data_import_service_type NOT NULL,
    metadata            JSONB,
    file_path           TEXT NOT NULL,
    from_date           TIMESTAMPTZ NOT NULL DEFAULT 'epoch',
    to_date             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE funkwhale_servers (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    host_url            TEXT NOT NULL UNIQUE,
    client_id           TEXT NOT NULL,
    client_secret       TEXT NOT NULL,
    scopes              TEXT NOT NULL,
    created             TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE funkwhale_tokens (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    user_id             INTEGER NOT NULL,
    funkwhale_server_id INTEGER NOT NULL,
    access_token        TEXT NOT NULL,
    refresh_token       TEXT NOT NULL,
    token_expiry        TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE TABLE navidrome_servers (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    host_url            TEXT NOT NULL UNIQUE,
    created             TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE TABLE navidrome_tokens (
    id                  INTEGER GENERATED ALWAYS AS IDENTITY,
    user_id             INTEGER NOT NULL,
    navidrome_server_id INTEGER NOT NULL,
    username            TEXT NOT NULL,
    encrypted_password  TEXT NOT NULL,   
    created             TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- The following line is now executed by the init-db action from manage.py. If you create a DB without the init-db function
-- you will need to execute the following GRANT in order to complete your DB setup.
--GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO listenbrainz;

CREATE TABLE playlist.playlist (
    id serial,
    mbid uuid not null default gen_random_uuid(),
    creator_id int not null, -- user.id; validated by the application
    name text not null,
    description text,
    public boolean not null,
    created timestamp with time zone default now() not null,
    last_updated timestamp with time zone default now() not null,
    copied_from_id int, -- id of another playlist
    created_for_id int,
    additional_metadata jsonb
);
CREATE TABLE playlist.playlist_recording (
    id serial,
    playlist_id int not null,  --FK playlist.id
    position int not null,
    mbid uuid not null,
    added_by_id int not null,  -- user.id; validated by the application
    created timestamp with time zone default now() not null,
    additional_metadata jsonb
);
CREATE TABLE playlist.playlist_collaborator (
    playlist_id int not null,  -- FK playlist.id
    collaborator_id int not null  -- link to user.id in main database
);
CREATE TABLE playlist.playlist_tag (
    id serial,
    playlist_id int not null,  -- FK playlist.playlist.id
    tag text not null,
    created timestamp with time zone default now() not null,
    UNIQUE (playlist_id, tag)
);

CREATE TABLE excessive_listens_state (
    entity_type           VARCHAR NOT NULL,
    stats_range           VARCHAR NOT NULL,
    latest_generation     BIGINT NOT NULL DEFAULT 0,
    published_generation  BIGINT NOT NULL DEFAULT 0,
    last_published_at     TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (entity_type, stats_range)
);

CREATE TABLE excessive_listens_runs (
    run_id                UUID PRIMARY KEY,
    entity_type           VARCHAR NOT NULL,
    stats_range           VARCHAR NOT NULL,
    generation            BIGINT NOT NULL,
    status                VARCHAR NOT NULL DEFAULT 'in_progress',
    total_records         INTEGER,
    created_at            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    completed_at          TIMESTAMP WITH TIME ZONE
);

CREATE TABLE excessive_listens_staging (
    id                    SERIAL PRIMARY KEY,
    run_id                UUID NOT NULL,
    user_id               INTEGER NOT NULL,
    entity_type           VARCHAR NOT NULL,
    stats_range           VARCHAR NOT NULL,
    entity_key            VARCHAR(64) NOT NULL,
    entity_name           TEXT NOT NULL,
    entity_mbid           UUID,
    artist_name           TEXT,
    release_name          TEXT,
    listen_count          INTEGER NOT NULL,
    threshold             INTEGER NOT NULL DEFAULT 500,
    CONSTRAINT excessive_listens_staging_unique UNIQUE (run_id, user_id, entity_type, stats_range, entity_key)
);

CREATE TABLE excessive_listens (
    id                    SERIAL PRIMARY KEY,
    user_id               INTEGER NOT NULL,
    entity_type           VARCHAR NOT NULL,
    stats_range           VARCHAR NOT NULL,
    entity_key            VARCHAR(64) NOT NULL,
    entity_name           TEXT NOT NULL,
    entity_mbid           UUID,
    artist_name           TEXT,
    release_name          TEXT,
    listen_count          INTEGER NOT NULL,
    threshold             INTEGER NOT NULL DEFAULT 500,
    generation            BIGINT NOT NULL,
    last_updated          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT excessive_listens_user_slice_unique UNIQUE (user_id, entity_type, stats_range, entity_key)
);

COMMIT;
