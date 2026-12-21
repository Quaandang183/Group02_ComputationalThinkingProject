-- =============================================================================
-- TripWise Auth Password Security Rollback (PostgreSQL / Supabase)
-- File: 20261221_05_auth_password_security.rollback.sql
--
-- WARNING:
--   Rolling back drops pending password reset challenges and removes
--   `users.token_version`, which disables server-side session revocation.
--   Take a database backup before running this rollback script.
-- =============================================================================

BEGIN;

DROP INDEX IF EXISTS idx_pw_reset_expires_at;
DROP INDEX IF EXISTS idx_pw_reset_email_created;
DROP INDEX IF EXISTS idx_pw_reset_email_hash;
DROP INDEX IF EXISTS idx_pw_reset_user_id;
DROP TABLE IF EXISTS password_reset_challenges;

ALTER TABLE users DROP COLUMN IF EXISTS token_version;

COMMIT;
