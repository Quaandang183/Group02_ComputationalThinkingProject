-- Rollback: 20261217_03_places_metadata_rollback.sql
-- WARNING: Prefer rolling back application code while KEEPING these columns to avoid data loss.
-- Only run the DROP COLUMN statements below if you have a verified backup and explicitly want to remove the columns.

BEGIN;

-- Optional: restore NOT NULL on is_indoor ONLY after backfilling NULLs
-- UPDATE places SET is_indoor = FALSE WHERE is_indoor IS NULL;
-- ALTER TABLE places ALTER COLUMN is_indoor SET DEFAULT FALSE;
-- ALTER TABLE places ALTER COLUMN is_indoor SET NOT NULL;

-- Destructive rollback (commented out by default to prevent accidental data loss):
-- ALTER TABLE places DROP COLUMN IF EXISTS opening_schedule;
-- ALTER TABLE places DROP COLUMN IF EXISTS opening_hours_raw;
-- ALTER TABLE places DROP COLUMN IF EXISTS verified_at;
-- ALTER TABLE places DROP COLUMN IF EXISTS source_type;
-- ALTER TABLE places DROP COLUMN IF EXISTS weather_suitability;
-- ALTER TABLE places DROP COLUMN IF EXISTS price_metadata;

COMMIT;
