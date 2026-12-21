-- =============================================================================
-- TripWise Auth Password Security Migration (PostgreSQL / Supabase)
-- File: 20261221_05_auth_password_security.sql
--
-- Scope:
--   1. Add `token_version` INTEGER NOT NULL DEFAULT 0 to `users` for server-side
--      JWT session invalidation after password change / password reset.
--   2. Create `password_reset_challenges` table storing ONLY keyed HMAC hashes
--      of 6-digit OTPs, email hashes, and single-use reset authorization tokens.
--   3. Enable Supabase RLS and REVOKE direct access from `anon` / `authenticated`
--      so recovery records are NEVER exposed via public PostgREST Data API.
--
-- Safe & Idempotent:
--   - Preserves all existing `users`, `user_profiles`, `trips`, and financial rows.
--   - Safe to re-run inside a single transaction.
--   - DO NOT run against production without a backup; test on staging first.
-- =============================================================================

BEGIN;

-- 1. Verify prerequisite `users` table exists and check `token_version` column type
DO $$
DECLARE
    col_type text;
BEGIN
    IF to_regclass('users') IS NULL THEN
        RAISE EXCEPTION 'Table users does not exist in schema %', current_schema();
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND table_name = 'users'
      AND column_name = 'token_version';
    IF col_type IS NOT NULL AND col_type NOT IN ('integer', 'bigint', 'smallint') THEN
        RAISE EXCEPTION 'Column users.token_version exists with unexpected type: %', col_type;
    END IF;
END $$;

-- 2. Add server-side session version column (existing users keep value 0; existing JWTs remain valid until password change)
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0;

-- 3. Create password reset challenge table (never stores plaintext OTP or reset token)
CREATE TABLE IF NOT EXISTS password_reset_challenges (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NULL REFERENCES users(id) ON DELETE CASCADE,
    email_hash VARCHAR(64) NOT NULL,
    otp_hash VARCHAR(64) NOT NULL,
    reset_token_hash VARCHAR(64) NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    reset_token_expires_at TIMESTAMPTZ NULL,
    verified_at TIMESTAMPTZ NULL,
    consumed_at TIMESTAMPTZ NULL,
    invalidated_at TIMESTAMPTZ NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    request_ip VARCHAR(64) NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_pw_reset_attempt_non_negative CHECK (attempt_count >= 0),
    CONSTRAINT chk_pw_reset_max_attempts_positive CHECK (max_attempts >= 1)
);

-- 4. Indexes for active lookup, resend cooldown, and cleanup jobs
CREATE INDEX IF NOT EXISTS idx_pw_reset_user_id ON password_reset_challenges (user_id);
CREATE INDEX IF NOT EXISTS idx_pw_reset_email_hash ON password_reset_challenges (email_hash);
CREATE INDEX IF NOT EXISTS idx_pw_reset_email_created ON password_reset_challenges (email_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_pw_reset_expires_at ON password_reset_challenges (expires_at);

-- 5. Supabase Data API security hardening (block public anon / authenticated access)
ALTER TABLE password_reset_challenges ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE password_reset_challenges FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE password_reset_challenges FROM authenticated;
    END IF;
END $$;

COMMIT;
