BEGIN;

-- LB-2097: allow connecting to Navidrome with an OpenSubsonic API key instead of a password.
-- A connection stores either an encrypted password or an encrypted API key.
ALTER TABLE navidrome_tokens ADD COLUMN encrypted_api_key TEXT;
ALTER TABLE navidrome_tokens ALTER COLUMN encrypted_password DROP NOT NULL;
ALTER TABLE navidrome_tokens
    ADD CONSTRAINT navidrome_tokens_has_credential
    CHECK (encrypted_password IS NOT NULL OR encrypted_api_key IS NOT NULL);

COMMIT;
