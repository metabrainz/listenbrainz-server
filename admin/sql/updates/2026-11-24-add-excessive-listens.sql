BEGIN;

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
    completed_at          TIMESTAMP WITH TIME ZONE,
    CONSTRAINT excessive_listens_runs_state_fk
        FOREIGN KEY (entity_type, stats_range)
        REFERENCES excessive_listens_state (entity_type, stats_range)
        ON DELETE CASCADE
);
CREATE INDEX excessive_listens_runs_slice_idx ON excessive_listens_runs (entity_type, stats_range, generation DESC);
CREATE INDEX excessive_listens_runs_status_created_idx ON excessive_listens_runs (status, created_at);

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
    CONSTRAINT excessive_listens_staging_unique UNIQUE (run_id, user_id, entity_type, stats_range, entity_key),
    CONSTRAINT excessive_listens_staging_run_id_fk
        FOREIGN KEY (run_id)
        REFERENCES excessive_listens_runs (run_id)
        ON DELETE CASCADE,
    CONSTRAINT excessive_listens_staging_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES "user" (id)
        ON DELETE CASCADE
);
CREATE INDEX excessive_listens_staging_run_id_idx ON excessive_listens_staging (run_id);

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
    CONSTRAINT excessive_listens_user_slice_unique UNIQUE (user_id, entity_type, stats_range, entity_key),
    CONSTRAINT excessive_listens_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES "user" (id)
        ON DELETE CASCADE
);
CREATE INDEX excessive_listens_slice_idx ON excessive_listens (entity_type, stats_range);
CREATE INDEX excessive_listens_user_id_idx ON excessive_listens (user_id);
CREATE INDEX excessive_listens_count_idx ON excessive_listens (listen_count DESC);

COMMIT;
