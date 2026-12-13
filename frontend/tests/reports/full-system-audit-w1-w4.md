# TripWise Frontend — Báo Cáo Tổng Kiểm Tra Toàn Hệ Thống (5 Vòng Gate: Tuần 1 → Tuần 4)

- **Ngày tổng kiểm tra:** 2026-12-13
- **Phạm vi chỉnh sửa:** Duy nhất bên trong `frontend/` (đối chiếu chỉ đọc `backend/`)
- **Phiên bản đóng gói:** Vite 8.3.8 MPA (`dist/`, 16 màn hình + `index.html`) + Capacitor 8.6.2 Android (`com.tripwise.app`)

---

## 1. Đối Chiếu & Đồng Bộ Hợp Đồng Frontend ↔ Backend (`backend/` chỉ đọc)

| Nhóm API | Route Backend (`backend/main.py`, `auth_routes.py`, `trip_routes.py`, `culture_routes.py`) | Service Frontend (`frontend/src/js/services/`) | Khớp Schema `extra="forbid"` & Lỗi FastAPI |
| :--- | :--- | :--- | :---: |
| **Auth** | `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `GET /api/v1/auth/me` | `auth.service.js` (`PUT/DELETE /me` tự fallback cục bộ khi Backend trả `404/405`) | **Khớp 100%** (tự đồng bộ `groupService.syncOwnerFromUser` cả Real API & Mock) |
| **AI Planning** | `POST /api/v1/trips/generate`, `POST /api/v1/trips/{id}/replan-feedback`, `POST /api/v1/trips/{id}/apply`, `GET /api/v1/trips`, `GET /api/v1/trips/{id}` | `trips.service.js` | **Khớp 100%** (`CreateTripRequest`, `FrontendFeedback`, `EmptyApply`) |
| **Manual Edit & Explore** | `PUT /api/v1/trips/{id}/manual-edit`, `GET /api/v1/culture/explore` | `trips.service.js` (`sanitizeManualEditDays`, `applyPlaceToTripDay`) | **Khớp 100%** (đã bổ sung tính khung giờ nối tiếp tránh lỗi chồng lấn `DraftDay`) |
| **Group & Check-in** | `POST /api/v1/trips/{id}/invite`, `POST /api/v1/trips/join/{code}`, `POST /api/v1/trips/{id}/items/{item_id}/checkin` | `group.service.js`, `trips.service.js` | **Khớp 100%** (`InviteRequest`, `CheckinRequest`, `CHECKIN_OUT_OF_RANGE`, `ALREADY_CHECKED_IN`) |
| **Smart Notice** | `GET /api/v1/notifications`, `PATCH /api/v1/notifications/{id}/read`, `POST /api/v1/trips/{id}/resolve-conflict` | `notifications.service.js` | **Khớp 100%** (`ResolveConflictRequest` ép `notification_id` sang `int` khi gọi Real API) |
| **Expenses & Budget** | `GET /api/v1/trips/{id}/expenses`, `POST /api/v1/trips/{id}/expenses` | `expenses.service.js`, `finance/budget.js` | **Khớp 100%** (`ExpenseRequest` chuẩn `split_type: "EQUAL"`, `participant_ids`) |
| **Export PDF** | `GET /api/v1/trips/{id}/export/pdf` (alias `/pdf`) | `trips/export.js`, `native/share.js` | **Khớp 100%** (Ưu tiên 1 gọi FastAPI PDF → Ưu tiên 2 Client `pdfmake` A4 tiếng Việt) |
| **Error Envelope & CORS** | `{"detail": ..., "error": {"code", "message", "details"}}`, HTTP `401/403/404/409/422/429/5xx` | `core/api-client.js`, `core/config.js`, `.env.example` | **Khớp 100%** (`extractDetailMessage`, auto `Bearer`, AI timeout `35s`, dedupe) |

> **Ghi chú môi trường Python cục bộ:** Môi trường Python trên máy kiểm thử hiện chưa cài `sqlalchemy`/virtualenv của Backend nên chưa boot tiến trình `uvicorn` cục bộ; toàn bộ đối chiếu đã được kiểm tra trực tiếp trên mã nguồn router & Pydantic schema `backend/` (chỉ đọc) kết hợp kiểm thử Dual-Mode Priority/Fallback HTTP thật trên `vite preview`.

---

## 2. Kết Quả 5 Vòng Kiểm Soát Tuần Tự (Gate 1 → Gate 5)

| Vòng kiểm tra | Bộ script thực thi | Trạng thái | Kết quả định lượng thực tế |
| :--- | :--- | :---: | :--- |
| **Vòng 1 — Tuần 1** | `verify_images_paths.py`, `check_links.py`, `w1_checklist_audit.py`, `audit_week1_final.mjs` | **PASS** | `broken_images: 0`, `broken_links: 0`, `dead_hash: 0`, `legacy_files: all False`, root redirect `index.html → intro.html` PASS, `42/42` viewport checks PASS, `LovedModal` PASS, `0` lỗi 404/Console. |
| **Vòng 2 — Tuần 2** | `test_e2e_week2_full.mjs`, `audit_week2_full_system.mjs` | **PASS** | `E2E-01 → E2E-06` `allPass: true` (Auth, validation ngân sách thấp `< 200.000 ₫`, Generate → Proposal 6 mục ngân sách → Re-plan Bản 2 → Apply → Itinerary/Home sync, xử lý lỗi `401/429/408/Network`), `0` 404, `0` Console errors. |
| **Vòng 3 — Tuần 3** | `test_week3_foundation.mjs`, `test_legal_pages.mjs`, `test_e2e_week3_full.mjs` | **PASS** | `allPass: true`: Native Haversine (`31.1m`/`3668.3m`), 2 trang pháp lý `terms.html` & `privacy.html` khung Mobile, `W3-E2E-01 → W3-E2E-06` (Map 8 markers + 4 polylines + GPS dot, QR `TW-DL88` + Join 4 thành viên, Check-in `> 300m` chặn / `<= 300m` bền vững, Smart Notice đổi điểm, Edit/Explore, HTTP `429`). |
| **Vòng 4 — Tuần 4** | `test_e2e_week4_full.mjs` | **PASS** | `W4-E2E-01 → W4-E2E-05` `allPass: true`: Offline banner, Budget 6 nhóm + 7 vòng tròn SVG + `0 NaN`, chia tiền lẻ `100.000 / 3 = [33334, 33333, 33333]` (`exactTotal: true`), Settle reload & đồng bộ `1.150.000 ₫` sang `budget.html`, Profile/History/Delete Account (`"XÓA"`), Xuất PDF `62.503 bytes` `%PDF-` chuẩn tiếng Việt, **48/48 viewport checks PASS trên 16/16 màn hình** (`360×800`, `393×852`, `412×915`). |
| **Vòng 5 — Full Sync & Build** | `npm run build`, `npx cap sync android`, kiểm tra `AndroidManifest.xml` & `assets/public/` | **PASS** | `vite build` exit code `0`, `cap sync android` exit code `0`; đủ 16 màn hình HTML, 61 ảnh, Leaflet & `pdfmake`/`vfs_fonts` trong `android/app/src/main/assets/public/`; `AndroidManifest.xml` có đủ `INTERNET`, `usesCleartextTraffic="true"` và `FileProvider`. |

---

## 3. Nhật Ký Tự Phát Hiện & Sửa Lỗi Trong Đợt Tổng Kiểm Tra Này
- **Giai đoạn đối chiếu Backend ↔ Frontend (`FIXED & PASS`):**
  1. `frontend/src/js/services/trips.service.js` (`applyPlaceToTripDay`): phát hiện khung giờ cố định `16:30–18:00` khi thêm điểm mới có thể gây lỗi chồng lấn `422` với `DraftDay.validate_stop_order` của FastAPI nếu điểm cuối ngày kết thúc sau `16:15` → đã tự động tính khung giờ nối tiếp hợp lệ sau điểm cuối (`+15p`, không chồng lấn) và không gửi `item_id` giả khi ở Real API Mode.
  2. `frontend/src/js/services/auth.service.js` (`login` & `register`): bổ sung gọi `groupService.syncOwnerFromUser(response.user)` cả ở nhánh Real API Mode để đồng bộ tức thì tên/avatar chủ nhóm ngay sau khi đăng nhập/đăng ký với FastAPI thật.
- **Vòng 1 (Tuần 1):** `0 lỗi phát sinh`.
- **Vòng 2 (Tuần 2):** `0 lỗi phát sinh`.
- **Vòng 3 (Tuần 3):** `0 lỗi phát sinh`.
- **Vòng 4 (Tuần 4):** `0 lỗi phát sinh`.
- **Vòng 5 (Final Build & Android Sync):** `0 lỗi phát sinh`.
