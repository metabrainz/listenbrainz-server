BEGIN;

UPDATE user_setting
   SET flair = jsonb_build_object('flair', flair, 'display_preference', 'all')
 WHERE flair IS NOT NULL
   AND jsonb_typeof(flair) != 'object';

COMMIT;
