# TripWise Database Migrations (BE-01-R)

Dự án hiện chưa sử dụng Alembic; schema được quản lý bằng SQLAlchemy ORM (`backend/app/database/models.py`) kết hợp SQL migration chạy thủ công trên PostgreSQL/Supabase.

## Migration hiện có

- **UP:** `20261217_01_be01r_trip_revision_and_cost_default.sql`
- **ROLLBACK:** `20261217_01_be01r_trip_revision_and_cost_default.rollback.sql`

## Quy trình triển khai an toàn (Expand → Migrate → Switch)

1. **Sao lưu dữ liệu** trên Supabase/PostgreSQL trước khi chạy migration.
2. **Chạy file UP** trên môi trường staging/test trước, sau đó kiểm tra:
   - `SELECT id, revision, budget_breakdown->>'_revision' AS json_rev, updated_at FROM trips LIMIT 10;`
   - `SELECT column_default FROM information_schema.columns WHERE table_name='itineraries' AND column_name='estimated_cost';` (phải là `NULL`).
3. **Chạy file UP trên Supabase production** khi đã xác nhận staging đạt.
   - Lưu ý: Backend hiện tại **vẫn chạy bình thường** cả trước và sau khi áp dụng file UP vì runtime vẫn đọc/ghi `budget_breakdown['_revision']` cho đến bước 4.
4. **Bước chuyển đổi (đợt release kế tiếp sau khi DB đã migrate xong):**
   - Thêm cột `Trip.revision` và `Trip.updated_at` vào `backend/app/database/models.py`.
   - Chuyển sang SQL-level OCC (`UPDATE trips SET revision = revision + 1, updated_at = NOW() WHERE id = :id AND revision = :expected` + kiểm tra `rowcount == 1`), đồng bộ song song `budget_breakdown['_revision']` nếu còn client cũ đọc JSON.
5. **Nếu cần hoàn tác:** chạy `20261217_01_be01r_trip_revision_and_cost_default.rollback.sql` (đồng bộ ngược `trips.revision` về `budget_breakdown['_revision']` trước khi drop cột).
