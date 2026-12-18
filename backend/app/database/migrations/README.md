# TripWise Database Migrations

Dự án hiện chưa sử dụng Alembic; schema được quản lý bằng SQLAlchemy ORM (`backend/app/database/models.py`) kết hợp SQL migration chạy thủ công trên PostgreSQL/Supabase.

## Danh sách Migration hiện có

### 1. BE-01-R — Trip Revision & `itineraries.estimated_cost` Default

- **UP:** `20261217_01_be01r_trip_revision_and_cost_default.sql`
- **ROLLBACK:** `20261217_01_be01r_trip_revision_and_cost_default.rollback.sql`

#### Quy trình triển khai an toàn (Expand → Migrate → Switch)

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

---

### 2. PR #38 (R01) — `places` Metadata

- **UP:** [20261217_03_places_metadata.sql](./20261217_03_places_metadata.sql)
- **ROLLBACK:** [20261217_03_places_metadata_rollback.sql](./20261217_03_places_metadata_rollback.sql)

#### 1. Sao lưu trước khi chạy (Bắt buộc trên PostgreSQL/Supabase)

```sql
CREATE TABLE places_backup_20261217 AS TABLE places;
```

Hoặc xuất dump trước khi nâng cấp:

```bash
pg_dump "$DATABASE_URL" -t places > places_backup_20261217.sql
```

#### 2. Chạy Migration

- **PostgreSQL / Supabase:** chạy file [20261217_03_places_metadata.sql](./20261217_03_places_metadata.sql) trong Supabase SQL Editor hoặc qua `psql "$DATABASE_URL" -f 20261217_03_places_metadata.sql`.
  - Script dùng `BEGIN; ... COMMIT;`, kiểm tra kiểu cột nếu đã tồn tại, và chạy lại lần 2 không lỗi.
  - Không xóa hoặc tạo lại bảng `places`.
  - Không chạm vào bảng `trips`, `itineraries`, `trip_members` hay dữ liệu ngoài catalog.
- **SQLite (môi trường test cũ):** hàm `ensure_places_schema_columns()` trong `seed.py` (hoặc migration tương đương) tự bổ sung các cột còn thiếu bằng `ALTER TABLE places ADD COLUMN ...` trước khi seed.

#### 3. Hướng dẫn Seed an toàn cập nhật catalog

```bash
cd backend
python app/database/seed.py --no-demo
```

- Chỉ chạy trên môi trường được xác nhận (staging/test độc lập trước khi áp dụng lên PostgreSQL/Supabase).
- Đảm bảo đã sao lưu bảng `places` trước khi nâng cấp schema và chạy seed.
- Seed được thiết kế idempotent, tôn trọng trạng thái kiểm duyệt/loại trừ hiện có và bảo toàn dữ liệu đã xác minh cũng như các bản ghi ngoài catalog.

#### 4. Khôi phục (Rollback)

- **Ưu tiên an toàn:** quay về commit code cũ nhưng **giữ nguyên các cột mới** trên DB để tránh mất dữ liệu đã thu thập/xác minh.
- **Chỉ xóa cột khi thực sự cần** (sau khi đã xác nhận có bản backup `places_backup_20261217`): mở comment các dòng `DROP COLUMN` trong [20261217_03_places_metadata_rollback.sql](./20261217_03_places_metadata_rollback.sql) và chạy trong transaction.

---

### 3. BE04.5 — User Profile Fields & Durable Debt Settlements (`trip_settlements`)

- **UP:** [20261218_04_be045_profile_and_settlements.sql](./20261218_04_be045_profile_and_settlements.sql)
- **ROLLBACK:** [20261218_04_be045_profile_and_settlements.rollback.sql](./20261218_04_be045_profile_and_settlements.rollback.sql)

#### 1. Thứ tự chạy Migration (Staging → Production)

1. `20261217_01_be01r_trip_revision_and_cost_default.sql` (BE-01-R)
2. `20261217_03_places_metadata.sql` (PR #38 / BE05.1)
3. `20261218_04_be045_profile_and_settlements.sql` (BE04.5)

#### 2. Sao lưu trước khi chạy (Bắt buộc trên PostgreSQL/Supabase)

```sql
CREATE TABLE user_profiles_backup_20261218 AS TABLE user_profiles;
```

#### 3. Nội dung thay đổi & bảo mật

- Bổ sung `bio`, `language` (default `'vi-VN'`), `currency` (default `'VND'`) vào `user_profiles` (nullable/default, tương thích ngược).
- Tạo bảng `trip_settlements` lưu lịch sử quyết toán công nợ với `CHECK (amount > 0)`, `CHECK (from_user_id <> to_user_id)`, `UNIQUE (trip_id, settlement_key)`, FK `ON DELETE RESTRICT` lên `users` để bảo toàn lịch sử tài chính nhóm.
- Bật **Row Level Security (RLS)** và thu hồi quyền `anon`/`authenticated` trực tiếp qua Supabase PostgREST Data API trên `trip_settlements`; chỉ Backend truy cập qua kết nối DB chính thức.

#### 4. Khôi phục (Rollback)

- **Ưu tiên an toàn:** rollback mã nguồn ứng dụng nhưng **giữ nguyên bảng `trip_settlements` và các cột `user_profiles`** để không mất lịch sử thanh toán.
- File [20261218_04_be045_profile_and_settlements.rollback.sql](./20261218_04_be045_profile_and_settlements.rollback.sql) comment sẵn toàn bộ lệnh phá hủy để tránh xóa nhầm dữ liệu.
