-- =============================================================================
-- TripWise BE04.5 Migration (PostgreSQL / Supabase)
-- File: 20261218_04_be045_profile_and_settlements.sql
--
-- Scope:
--   1. Add profile display columns (`bio`, `language`, `currency`) to `user_profiles`.
--   2. Create `trip_settlements` table for durable, ledger-bound debt settlements
--      with strict financial integrity constraints and foreign keys.
--   3. Harden Supabase PostgREST Data API exposure via RLS (deny direct anon/authenticated
--      bypass while allowing backend service role / database owner).
--
-- Safe & Idempotent:
--   - Does NOT drop, truncate, or alter existing data in `users`, `trips`, `expenses`,
--     `expense_splits`, or any other table.
--   - Safe to re-run multiple times inside a single transaction.
--   - Run ONLY after taking a database backup (staging first, then production).
-- =============================================================================

BEGIN;

-- 1. Verify prerequisite tables & detect column type mismatches on `user_profiles`
DO $$
DECLARE
    col_type text;
BEGIN
    IF to_regclass('user_profiles') IS NULL THEN
        RAISE EXCEPTION 'Table user_profiles does not exist in schema %', current_schema();
    END IF;
    IF to_regclass('trips') IS NULL OR to_regclass('users') IS NULL THEN
        RAISE EXCEPTION 'Tables trips/users must exist before creating trip_settlements';
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'user_profiles' AND column_name = 'bio';
    IF col_type IS NOT NULL AND col_type NOT IN ('text', 'character varying') THEN
        RAISE EXCEPTION 'Column user_profiles.bio exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'user_profiles' AND column_name = 'language';
    IF col_type IS NOT NULL AND col_type NOT IN ('character varying', 'text') THEN
        RAISE EXCEPTION 'Column user_profiles.language exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'user_profiles' AND column_name = 'currency';
    IF col_type IS NOT NULL AND col_type NOT IN ('character varying', 'text') THEN
        RAISE EXCEPTION 'Column user_profiles.currency exists with unexpected type: %', col_type;
    END IF;
END $$;

-- 2. Add missing profile fields to `user_profiles` (nullable/defaulted, backwards-compatible)
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS bio TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS language VARCHAR(20) DEFAULT 'vi-VN';
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS currency VARCHAR(10) DEFAULT 'VND';

-- 3. Create durable `trip_settlements` table synchronized with SQLAlchemy ORM (`TripSettlement`)
CREATE TABLE IF NOT EXISTS trip_settlements (
    id VARCHAR(64) PRIMARY KEY,
    trip_id VARCHAR(36) NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    from_user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    to_user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    amount NUMERIC(12, 2) NOT NULL,
    currency VARCHAR(10) NOT NULL DEFAULT 'VND',
    settlement_key VARCHAR(128) NOT NULL,
    confirmed_by_user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    max_expense_id INTEGER NULL,
    settled_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_trip_settlement_key UNIQUE (trip_id, settlement_key),
    CONSTRAINT chk_trip_settlement_amount_positive CHECK (amount > 0),
    CONSTRAINT chk_trip_settlement_distinct_users CHECK (from_user_id <> to_user_id)
);

-- 4. Indexes for settlement lookup and chronological ledger ordering
CREATE INDEX IF NOT EXISTS idx_trip_settlements_trip_id ON trip_settlements (trip_id);
CREATE INDEX IF NOT EXISTS idx_trip_settlements_from_user ON trip_settlements (from_user_id);
CREATE INDEX IF NOT EXISTS idx_trip_settlements_to_user ON trip_settlements (to_user_id);
CREATE INDEX IF NOT EXISTS idx_trip_settlements_trip_settled_at ON trip_settlements (trip_id, settled_at);

-- 5. Supabase Data API security hardening:
--    Enable RLS so `trip_settlements` is NOT publicly readable/writable via Supabase anon/authenticated
--    PostgREST roles without explicit policies. Backend connects via privileged DB role / service role.
ALTER TABLE trip_settlements ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE trip_settlements FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE trip_settlements FROM authenticated;
    END IF;
END $$;

COMMIT;
