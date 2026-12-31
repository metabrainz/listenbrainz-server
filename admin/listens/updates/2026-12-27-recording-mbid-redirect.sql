CREATE TABLE mapping.recording_mbid_redirect (
    old_mbid UUID PRIMARY KEY,
    new_mbid UUID NOT NULL
);
CREATE INDEX recording_mbid_redirect_new_mbid_idx ON mapping.recording_mbid_redirect (new_mbid);
