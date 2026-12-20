-- =============================================================================
-- TripWise BE-01-R Migration (PostgreSQL / Supabase)
-- File: 20261217_01_be01r_trip_revision_and_cost_default.sql
--
-- Mục tiêu:
--   1. R08: Bỏ DEFAULT 0 trên itineraries.estimated_cost để giá vé chưa rõ lưu NULL
--      (KHÔNG thay đổi dữ liệu lịch sử đã lưu 0).
--   2. R09: Bổ sung cột trips.revision (INTEGER NOT NULL DEFAULT 1) và
--      trips.updated_at (TIMESTAMPTZ NOT NULL DEFAULT NOW()), backfill từ
--      budget_breakdown->>'_revision' mà không reset revision hiện có.
--
-- QUAN TRỌNG:
--   - Chỉ chạy thủ công bởi Database owner trên staging/Supabase sau khi backup.
--   - Không chạy tự động trong BE-01-R.
--   - Backend hiện tại vẫn đọc/ghi budget_breakdown['_revision'] cho đến khi
--     migration này được áp dụng xong trên tất cả môi trường.
-- =============================================================================

BEGIN;

-- 1. R08: Cho phép itineraries.estimated_cost lưu NULL cho địa điểm chưa rõ giá vé.
--    Không cập nhật các dòng hiện tại có giá trị 0 để tránh suy đoán dữ liệu lịch sử.
ALTER TABLE itineraries
    ALTER COLUMN estimated_cost DROP DEFAULT;

-- 2. R09: Thêm cột revision và updated_at cho bảng trips (an toàn, idempotent).
ALTER TABLE trips
    ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1;

ALTER TABLE trips
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- 3. Backfill trips.revision từ budget_breakdown->>'_revision' nếu hợp lệ (>= 1).
--    Bảo toàn revision hiện có, không reset về 1 nếu JSON đã có revision > 1.
UPDATE trips
SET revision = GREATEST(
    revision,
    CASE
        WHEN budget_breakdown IS NOT NULL
             AND (budget_breakdown->>'_revision') ~ '^[0-9]+$'
             AND (budget_breakdown->>'_revision')::INTEGER >= 1
        THEN (budget_breakdown->>'_revision')::INTEGER
        ELSE 1
    END
),
updated_at = COALESCE(
    CASE
        WHEN created_at IS NOT NULL THEN created_at AT TIME ZONE 'UTC'
        ELSE NULL
    END,
    updated_at,
    NOW()
);

-- 4. Ràng buộc toàn vẹn revision >= 1.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_trips_revision_positive'
          AND conrelid = 'trips'::regclass
    ) THEN
        ALTER TABLE trips
            ADD CONSTRAINT chk_trips_revision_positive CHECK (revision >= 1);
    END IF;
END $$;

COMMIT;
