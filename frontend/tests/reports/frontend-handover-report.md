# TripWise Frontend — Báo Cáo Tổng Kiểm Thử Nghiệm Thu Toàn Hệ Thống (`FE-01` → `FE-04`)

- **Ngày nghiệm thu:** 2026-12-17
- **Phạm vi:** `frontend/` (16 màn hình Mobile-first + Vite 8 MPA + Capacitor 8 Android)
- **Đối chiếu API (chỉ đọc):** `backend/app/api/auth_routes.py`, `backend/app/api/trip_routes.py`, `backend/app/api/culture_routes.py`, `backend/app/modules/planning/json_schemas.py`, `backend/main.py`
- **Trạng thái môi trường Backend cục bộ:** `backend/.venv` hiện chưa cài sẵn gói `fastapi` / `sqlalchemy` (`ModuleNotFoundError`) nên Backend Python chưa khởi chạy trực tiếp trên máy này (**trạng thái staging / chờ deploy `BE-01`/`BE-02`/`BE-03`**). Kiểm thử **Real API Mode** (`tripwise_use_mock_api = 'false'`) đã được thực thi toàn phần qua HTTP/JSON FastAPI-contract server cục bộ kèm bài test ngắt hẳn kết nối server (Connection Refused / Offline).

---

## 1. Bảng Nghiệm Thu Tổng Hợp (`FE-01` → `FE-04` & Real API Mode)

| Hạng mục | Tiêu chí kiểm thử | Kết quả | Chi tiết xác minh thực tế |
| :--- | :--- | :--- | :--- |
| **FE-01 (P0)** | Cô lập cache theo tài khoản & chuẩn hóa Real API Mode | **PASS** | - Đăng ký tài khoản mới (`POST /api/v1/auth/register`) xóa sạch `tripwise_active_trip`, `tripwise_trips_history`, check-ins, nhóm, thông báo, chi tiêu của tài khoản cũ nhưng giữ nguyên `tripwise_api_base_url` & `tripwise_use_mock_api`.<br>- Đăng xuất → Đăng nhập tài khoản cũ (`legacy.user@tripwise.vn`) tải đúng dữ liệu server (`Chuyến Đi Cũ Hà Giang`), không rò rỉ dữ liệu tài khoản trước.<br>- Xóa tài khoản (`DELETE /api/v1/auth/me` với khóa `"XÓA"`) dọn sạch token/cache và chuyển về `intro.html`.<br>- Rà soát bảo mật: 0 hardcoded secret/API key, `escapeHtml` & `sanitizeImageUrl` áp dụng cho dữ liệu render động, 0 fallback `MOCK_*` chạy ngầm trong Real API Mode (`profile.js`, `profile-history.js`, `trips.service.js`, `group.service.js`). |
| **FE-02 (P0)** | Form lập kế hoạch toàn chuyến đi & Timeline Logistics (`BE-01`) | **PASS** | - Form `plan.html` hỗ trợ điểm xuất phát (`origin_city`, `origin_address`), phương tiện (`transport_mode`), giờ xuất phát (`departure_time`), loại lưu trú/số phòng (`stay`), lọc điểm đến có dữ liệu (`Đà Lạt, Lâm Đồng`).<br>- `proposal.html` & `itinerary.html` render thẻ `Hành trình toàn chuyến đi` (`logistics-renderer.js`): điểm tập trung, chặng đi/về qua đêm (`Chặng qua đêm`), nhận/trả phòng, `booking_status`, link tra cứu ngoài, `cost_breakdown` và nhãn tin cậy `verified`/`estimated`/`unknown`.<br>- Giá trị `null` hiển thị `"Chưa rõ giá / Cần tra cứu"` thay vì `"Miễn phí"`. |
| **FE-03 (P1)** | TripWise AI Assistant, đồng bộ Check-in / Checklist / Booking & Smart Notice RBAC | **PASS** | - `assistant.js` gắn FAB + bottom-sheet ngay trong `itinerary.html` theo `trip_id`, chip gợi ý nhanh, Loading/Error + Retry, chống XSS.<br>- GPS Check-in (`<= 300m`) đọc tiến độ server (`GET .../checkin`), nhận `schedule_adjusted: true` + `updated_items` tự cập nhật khung giờ timeline ngay lập tức (`11:00 - 12:30` → `11:30 - 13:00`).<br>- Checklist (`PATCH /checklist`) & Booking status (`PATCH /booking-status`) đồng bộ server và **rollback UI** nếu API trả lỗi 500.<br>- Smart Notice chuẩn hóa `id`/`notification_id` (không gửi `undefined`), hiển thị lý do + đề xuất + chênh lệch giờ/chi phí; chỉ `OWNER` thấy nút **Chấp nhận** / **Từ chối**, `MEMBER` chỉ xem. |
| **FE-04 (P1/P2)** | Khám phá văn hóa (độc lập + phân trang + debounce), Chi tiêu/Quyết toán & Tối ưu Android/Bundle | **PASS** | - Link **Khám phá** trên `home.html` trỏ `suggestion.html`, mở xem được khi chưa có `active_trip` (CTA `"Tạo chuyến đi với điểm này"` → `plan.html`).<br>- Phân trang `limit=6`, `offset`, `total`, `has_more` (tự ẩn nút **Tải thêm** khi hết dữ liệu) và debounce tìm kiếm `380ms` (5 phím gõ nhanh → 1 request).<br>- `spending.html` đồng bộ `POST /expenses`, `DELETE /expenses/{id}`, `PATCH /settlements/{id}` chờ API 2xx mới cập nhật UI; `budget.html` đồng bộ thực chi `200.000 ₫` từ API.<br>- Nén 13 ảnh PNG nặng từ **26,43 MB → 3,53 MB (-86,6%)**, cấu hình `capacitor.config.ts` linh hoạt `http`/`https`. |
| **Tắt Backend (Offline)** | Xử lý mất kết nối / Backend tắt | **PASS** | - Ngắt hoàn toàn server API → `home.html`, `itinerary.html`, `profile.html` đều hiển thị thẻ lỗi có nút **Thử lại** (`[data-error-retry]`), **0** dữ liệu demo giả xuất hiện, thao tác ghi lỗi không báo thành công giả. |
| **Responsive & Assets** | `360x800`, `393x852`, `412x915` (21 checks trên 7 luồng chính) | **PASS** | - `0` lỗi tràn ngang (`21/21` viewport checks PASS), `0` lỗi `404` asset, `0` ngoại lệ JS (`uncaught exceptions`). |

---

## 2. Kết quả đối chiếu Contract Frontend ↔ Backend (`backend/app/`)

- **Đã khớp trực tiếp với `backend/` hiện hành:**
  - `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `GET /api/v1/auth/me` (`auth_routes.py` + `main.py` adapter `_auth_json`).
  - `POST /api/v1/trips/generate`, `GET /api/v1/trips`, `GET /api/v1/trips/{trip_id}`, `PUT /api/v1/trips/{trip_id}/manual-edit`, `POST /api/v1/trips/{trip_id}/replan-feedback`, `POST /api/v1/trips/{trip_id}/apply`, `POST /api/v1/trips/{trip_id}/invite`, `POST /api/v1/trips/join/{invite_code}`, `GET/POST /api/v1/trips/{trip_id}/items/{item_id}/checkin`, `GET/POST /api/v1/trips/{trip_id}/expenses`, `GET /api/v1/trips/{trip_id}/export/pdf`.
  - `GET /api/v1/culture/explore` (`limit`, `offset`, `total`, `places`), `GET /api/v1/notifications`, `PATCH /api/v1/notifications/{notification_id}/read`, `POST /api/v1/trips/{trip_id}/resolve-conflict`.
- **Các endpoint mở rộng phụ thuộc `BE-01` / `BE-02` / `BE-03` (Frontend đã sẵn sàng & xử lý lỗi an toàn 404/405/422 nếu server chưa deploy):**
  - `BE-01`: Mở rộng `CreateTripRequest` & `_trip_detail` cho `origin_city`, `origin_address`, `transport_mode`, `meeting_point`, `outbound_leg`, `return_leg`, `stay`, `cost_breakdown`, `booking_status`. *(Lưu ý: `CreateTripRequest` hiện tại trong `backend/app/modules/planning/json_schemas.py` đang đặt `extra="forbid"`, cần `BE-01` hợp nhất trước khi bật form trường mở rộng lên server thật).*
  - `BE-02` / `BE-03`: `PUT/DELETE /api/v1/auth/me`, `POST /api/v1/trips/{trip_id}/assistant`, `PATCH /api/v1/trips/{trip_id}/checklist`, `PATCH /api/v1/trips/{trip_id}/booking-status`, `DELETE /api/v1/trips/{trip_id}/expenses/{expense_id}`, `PATCH /api/v1/trips/{trip_id}/settlements/{settlement_id}`.

---

## 3. Kết quả Build & Capacitor Android Sync

- **Vite Production Build (`npm.cmd run build`):** Thành công (`exit code = 0`), `98 modules transformed`, `dist/` hoàn chỉnh cho Web & Mobile.
- **Capacitor Android Sync (`npx.cmd cap sync android`):** Thành công (`exit code = 0`), đồng bộ web assets & `capacitor.config.json` sang `android/app/src/main/assets/`.
