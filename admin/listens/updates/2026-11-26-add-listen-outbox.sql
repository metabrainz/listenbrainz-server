-- Apply in the user-partitioned listens database before deploying the writer and relay.
BEGIN;

-- Rows are published at least once. A broker failure never rolls back a listen.
CREATE TABLE listen_event_outbox (
    id              BIGINT GENERATED ALWAYS AS IDENTITY NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('insert', 'delete', 'delete_history')),
    payload         JSONB NOT NULL,
    queued_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    published_at    TIMESTAMPTZ
);

ALTER TABLE listen_event_outbox ADD CONSTRAINT listen_event_outbox_pkey PRIMARY KEY (id);

CREATE INDEX listen_outbox_pending_insert_idx ON listen_event_outbox (id)
    WHERE published_at IS NULL AND kind = 'insert';
CREATE INDEX listen_outbox_pending_delete_idx ON listen_event_outbox (id)
    WHERE published_at IS NULL AND kind <> 'insert';
CREATE INDEX listen_outbox_published_idx ON listen_event_outbox (published_at)
    WHERE published_at IS NOT NULL;

COMMIT;
