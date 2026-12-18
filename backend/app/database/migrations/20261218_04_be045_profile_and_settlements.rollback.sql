-- =============================================================================
-- TripWise BE04.5 Rollback Migration (PostgreSQL / Supabase)
-- File: 20261218_04_be045_profile_and_settlements.rollback.sql
--
-- WARNING:
--   - Prefer rolling back application code while KEEPING `trip_settlements` and
--     `user_profiles.(bio, language, currency)` to preserve user profiles and
--     financial settlement audit history.
--   - Only uncomment and execute the destructive statements below AFTER confirming
--     a verified backup exists and settlement records are no longer required.
-- =============================================================================

BEGIN;

-- Non-destructive default: keep all columns and settlement records intact.
-- Uncomment ONLY for full destructive rollback after backup verification:
--
-- DROP INDEX IF EXISTS idx_trip_settlements_trip_settled_at;
-- DROP INDEX IF EXISTS idx_trip_settlements_to_user;
-- DROP INDEX IF EXISTS idx_trip_settlements_from_user;
-- DROP INDEX IF EXISTS idx_trip_settlements_trip_id;
-- DROP TABLE IF EXISTS trip_settlements;
--
-- ALTER TABLE user_profiles DROP COLUMN IF EXISTS currency;
-- ALTER TABLE user_profiles DROP COLUMN IF EXISTS language;
-- ALTER TABLE user_profiles DROP COLUMN IF EXISTS bio;

COMMIT;
