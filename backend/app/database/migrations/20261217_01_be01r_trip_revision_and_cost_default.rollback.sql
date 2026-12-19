-- =============================================================================
-- TripWise BE-01-R Rollback Migration (PostgreSQL / Supabase)
-- File: 20261217_01_be01r_trip_revision_and_cost_default.rollback.sql
--
-- Mục tiêu:
--   Hoàn tác an toàn migration 20261217_01_be01r_trip_revision_and_cost_default.sql
--   mà không làm mất giá trị revision mới nhất (đồng bộ ngược vào budget_breakdown).
-- =============================================================================

BEGIN;

-- 1. Đồng bộ giá trị revision hiện tại trở lại budget_breakdown['_revision'] trước khi xóa cột.
UPDATE trips
SET budget_breakdown = COALESCE(budget_breakdown, '{}'::jsonb) || jsonb_build_object('_revision', GREATEST(revision, 1))
WHERE revision IS NOT NULL;

-- 2. Gỡ ràng buộc và cột bổ sung trên bảng trips.
ALTER TABLE trips
    DROP CONSTRAINT IF EXISTS chk_trips_revision_positive;

ALTER TABLE trips
    DROP COLUMN IF EXISTS updated_at;

ALTER TABLE trips
    DROP COLUMN IF EXISTS revision;

-- 3. Khôi phục default cũ cho itineraries.estimated_cost (nếu cần quay về schema trước BE-01-R).
ALTER TABLE itineraries
    ALTER COLUMN estimated_cost SET DEFAULT 0.0;

COMMIT;
