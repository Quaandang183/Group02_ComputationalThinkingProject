-- Migration: 20261217_03_places_metadata.sql
-- Scope: Add metadata, price_metadata, weather_suitability, weekly opening_schedule
--        and verification columns to `places`, and allow `is_indoor` to be NULL.
-- Safe & Idempotent: Does NOT drop/recreate tables or touch `trips`/`itineraries`.

BEGIN;

-- 1. Verify existing `places` table & detect type mismatches if any of the 6 columns already exist
DO $$
DECLARE
    col_type text;
BEGIN
    IF to_regclass('places') IS NULL THEN
        RAISE EXCEPTION 'Table places does not exist in schema %', current_schema();
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'price_metadata';
    IF col_type IS NOT NULL AND col_type NOT IN ('jsonb', 'json') THEN
        RAISE EXCEPTION 'Column places.price_metadata already exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'opening_schedule';
    IF col_type IS NOT NULL AND col_type NOT IN ('jsonb', 'json') THEN
        RAISE EXCEPTION 'Column places.opening_schedule already exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'weather_suitability';
    IF col_type IS NOT NULL AND col_type NOT IN ('character varying', 'text') THEN
        RAISE EXCEPTION 'Column places.weather_suitability already exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'source_type';
    IF col_type IS NOT NULL AND col_type NOT IN ('character varying', 'text') THEN
        RAISE EXCEPTION 'Column places.source_type already exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'verified_at';
    IF col_type IS NOT NULL AND col_type NOT IN ('timestamp with time zone') THEN
        RAISE EXCEPTION 'Column places.verified_at already exists with unexpected type: %', col_type;
    END IF;

    SELECT data_type INTO col_type
    FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'places' AND column_name = 'opening_hours_raw';
    IF col_type IS NOT NULL AND col_type NOT IN ('text', 'character varying') THEN
        RAISE EXCEPTION 'Column places.opening_hours_raw already exists with unexpected type: %', col_type;
    END IF;
END $$;

-- 2. Add missing columns to `places`
ALTER TABLE places ADD COLUMN IF NOT EXISTS price_metadata JSONB DEFAULT '{}'::jsonb;
ALTER TABLE places ADD COLUMN IF NOT EXISTS weather_suitability VARCHAR(30);
ALTER TABLE places ADD COLUMN IF NOT EXISTS source_type VARCHAR(50);
ALTER TABLE places ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ;
ALTER TABLE places ADD COLUMN IF NOT EXISTS opening_hours_raw TEXT;
ALTER TABLE places ADD COLUMN IF NOT EXISTS opening_schedule JSONB DEFAULT '{}'::jsonb;

-- 3. Allow `is_indoor` to be NULL for unknown weather suitability (keep existing False values)
ALTER TABLE places ALTER COLUMN is_indoor DROP DEFAULT;
ALTER TABLE places ALTER COLUMN is_indoor DROP NOT NULL;

COMMIT;
