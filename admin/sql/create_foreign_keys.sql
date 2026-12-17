BEGIN;

ALTER TABLE api_compat.token
    ADD CONSTRAINT token_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE api_compat.session
    ADD CONSTRAINT session_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE reported_users
    ADD CONSTRAINT  reporter_user_id_foreign_key
    FOREIGN KEY (reporter_user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE reported_users
    ADD CONSTRAINT  reported_user_id_foreign_key
    FOREIGN KEY (reported_user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE external_service_oauth
    ADD CONSTRAINT external_service_oauth_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE listens_importer
    ADD CONSTRAINT listens_importer_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE listens_importer
    ADD CONSTRAINT listens_importer_external_service_oauth_id_foreign_key
    FOREIGN KEY (external_service_oauth_id)
    REFERENCES external_service_oauth (id)
    ON DELETE SET NULL;

ALTER TABLE recommendation.cf_recording
    ADD CONSTRAINT cf_recording_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE recommendation.recommender
    ADD CONSTRAINT recommender_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE recommendation.recording_session
    ADD CONSTRAINT recording_session_recommender_session_foreign_key
    FOREIGN KEY (session_id)
    REFERENCES recommendation.recommender_session (id)
    ON DELETE CASCADE;

ALTER TABLE recommendation.recommender_session
    ADD CONSTRAINT recommender_session_recommender_foreign_key
    FOREIGN KEY (recommender_id)
    REFERENCES recommendation.recommender (id)
    ON DELETE CASCADE;

ALTER TABLE recommendation.do_not_recommend
    ADD CONSTRAINT do_not_recommend_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_timeline_event
    ADD CONSTRAINT user_timeline_event_user_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE hide_user_timeline_event
    ADD CONSTRAINT hide_user_timeline_event_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE recording_feedback
    ADD CONSTRAINT recording_feedback_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

-- NOTE: If the foreign keys for the similar_user table changes, update the code in listenbrainz/db/similar_users.py !
ALTER TABLE recommendation.similar_user
    ADD CONSTRAINT similar_user_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE missing_musicbrainz_data
    ADD CONSTRAINT missing_mb_data_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_relationship
    ADD CONSTRAINT user_relationship_user_0_foreign_key
    FOREIGN KEY (user_0)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_relationship
    ADD CONSTRAINT user_relationship_user_1_foreign_key
    FOREIGN KEY (user_1)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE recommendation_feedback
    ADD CONSTRAINT recommendation_feedback_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE pinned_recording
    ADD CONSTRAINT pinned_recording_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_setting
    ADD CONSTRAINT user_setting_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE background_tasks
    ADD CONSTRAINT background_tasks_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_data_export
    ADD CONSTRAINT user_data_export_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE user_data_import
    ADD CONSTRAINT user_data_import_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE funkwhale_tokens
    ADD CONSTRAINT funkwhale_tokens_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE funkwhale_tokens
    ADD CONSTRAINT funkwhale_tokens_server_id_foreign_key
    FOREIGN KEY (funkwhale_server_id)
    REFERENCES funkwhale_servers (id)
    ON DELETE CASCADE;

ALTER TABLE navidrome_tokens
    ADD CONSTRAINT navidrome_tokens_user_id_foreign_key
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE navidrome_tokens
    ADD CONSTRAINT navidrome_tokens_server_id_foreign_key
    FOREIGN KEY (navidrome_server_id)
    REFERENCES navidrome_servers (id)
    ON DELETE CASCADE;

ALTER TABLE playlist.playlist_recording
    ADD CONSTRAINT playlist_id_foreign_key
    FOREIGN KEY (playlist_id)
    REFERENCES "playlist".playlist (id)
    ON DELETE CASCADE;
ALTER TABLE playlist.playlist_collaborator
    ADD CONSTRAINT playlist_id_foreign_key
    FOREIGN KEY (playlist_id)
    REFERENCES "playlist".playlist (id)
    ON DELETE CASCADE;

ALTER TABLE playlist.playlist
    ADD CONSTRAINT playlist_creator_id_foreign_key
    FOREIGN KEY (creator_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE playlist.playlist
    ADD CONSTRAINT playlist_created_for_id_foreign_key
    FOREIGN KEY (created_for_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE playlist.playlist_collaborator
    ADD CONSTRAINT playlist_collaborator_id_foreign_key
    FOREIGN KEY (collaborator_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE playlist.playlist_recording
    ADD CONSTRAINT playlist_recording_added_by_id_foreign_key
    FOREIGN KEY (added_by_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE excessive_listens_runs
    ADD CONSTRAINT excessive_listens_runs_state_fk
    FOREIGN KEY (entity_type, stats_range)
    REFERENCES excessive_listens_state (entity_type, stats_range)
    ON DELETE CASCADE;

ALTER TABLE excessive_listens_staging
    ADD CONSTRAINT excessive_listens_staging_run_id_fk
    FOREIGN KEY (run_id)
    REFERENCES excessive_listens_runs (run_id)
    ON DELETE CASCADE;

ALTER TABLE excessive_listens_staging
    ADD CONSTRAINT excessive_listens_staging_user_id_fk
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

ALTER TABLE excessive_listens
    ADD CONSTRAINT excessive_listens_user_id_fk
    FOREIGN KEY (user_id)
    REFERENCES "user" (id)
    ON DELETE CASCADE;

COMMIT;
