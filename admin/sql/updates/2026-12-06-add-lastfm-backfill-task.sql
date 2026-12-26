-- background_tasks for importing a Last.fm user's history in chunks
ALTER TYPE background_tasks_type ADD VALUE 'lastfm_backfill';
