# Hướng dẫn Migration & Khôi phục (`places` Metadata — R01)

## 1. Sao lưu trước khi chạy (Bắt buộc trên PostgreSQL/Supabase)
```sql
CREATE TABLE places_backup_20261217 AS TABLE places;
```
Hoặc xuất dump trước khi nâng cấp:
```bash
pg_dump "$DATABASE_URL" -t places > places_backup_20261217.sql
```

## 2. Chạy Migration
- **PostgreSQL / Supabase**: chạy file [20261217_03_places_metadata.sql](./20261217_03_places_metadata.sql) trong Supabase SQL Editor hoặc qua `psql "$DATABASE_URL" -f 20261217_03_places_metadata.sql`.
  - Script dùng `BEGIN; ... COMMIT;`, kiểm tra kiểu cột nếu đã tồn tại, và chạy lại lần 2 không lỗi.
  - Không chạm vào bảng `trips`, `itineraries`, `trip_members` hay dữ liệu ngoài catalog.
- **SQLite (môi trường test cũ)**: hàm `ensure_places_schema_columns()` trong `seed.py` (hoặc migration tương đương) tự bổ sung các cột còn thiếu bằng `ALTER TABLE places ADD COLUMN ...` trước khi seed.

## 3. Chạy Seed cập nhật catalog
```bash
cd backend
python app/database/seed.py --no-demo
```

## 4. Khôi phục (Rollback)
- **Ưu tiên an toàn**: quay về commit code cũ nhưng **giữ nguyên các cột mới** trên DB để tránh mất dữ liệu đã thu thập/xác minh.
- **Chỉ xóa cột khi thực sự cần** (sau khi đã xác nhận có bản backup `places_backup_20261217`): mở comment các dòng `DROP COLUMN` trong [20261217_03_places_metadata_rollback.sql](./20261217_03_places_metadata_rollback.sql) và chạy trong transaction.
