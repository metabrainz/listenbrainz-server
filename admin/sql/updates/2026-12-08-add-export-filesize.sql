BEGIN;

ALTER TABLE user_data_export
    ADD COLUMN filesize BIGINT;

COMMIT;
