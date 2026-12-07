# Pull Request — Hoàn Thiện Mốc Tuần 3 (TripWise Frontend: Bản Đồ Leaflet, Gom Nhóm QR, GPS Check-in <= 300m, Smart Notice & Sửa Thủ Công / Explore)

- **Tiêu đề PR:** `feat(frontend): complete Week 3 interactive map, group QR invite, GPS check-in <=300m, Smart Notice & manual edit/explore`
- **Nhánh nguồn → Nhánh đích:** `frontend` → `main`

---

## 1. Tóm tắt mục tiêu & phạm vi hoàn thành (Tuần 1 + Tuần 2 + Tuần 3)

Pull Request này chốt hoàn chỉnh toàn bộ mốc **Tuần 3 Frontend** kế thừa liền mạch trên nền tảng **Tuần 1** (14 màn hình Responsive Mobile, CSS 3 tầng, Vite 8 MPA, Capacitor 8 Android) và **Tuần 2** (API Contract, HTTP Client `api-client.js`, Auth `login`/`register`/`/me`, Core AI Planning `Generate → Proposal → Re-plan → Apply → Itinerary → Home`).

Toàn bộ tính năng mới của **Tuần 3** hoạt động mượt ở **Mock Mode** (demo độc lập / APK Android offline khi chưa bật FastAPI) đồng thời khớp chuẩn schema `frontend/docs/api-contract-frontend.md` và định dạng lỗi `{"detail": "..."}` của FastAPI để sẵn sàng nối sang `REAL_API` ngay khi Backend hoàn thiện `trip_routes.py` & `culture_routes.py`.

---

## 2. Chi tiết thay đổi theo từng module

### `docs/` — Hợp đồng API mở rộng Tuần 3
- Cập nhật [`docs/api-contract-frontend.md`](docs/api-contract-frontend.md): bổ sung đầy đủ Request, Response (`200`/`201`) và Error (`400`/`401`/`403`/`404`/`409`/`422`/`429`) cho **8 endpoint Tuần 3**:
  - `POST /api/v1/trips/{trip_id}/invite` & `POST /api/v1/trips/join/{invite_code}`
  - `POST /api/v1/trips/{trip_id}/items/{item_id}/checkin`
  - `GET /api/v1/notifications`, `PATCH /api/v1/notifications/{notification_id}/read`, `POST /api/v1/trips/{trip_id}/resolve-conflict`
  - `PUT /api/v1/trips/{trip_id}/manual-edit` & `GET /api/v1/culture/explore`

### `src/js/core/` & `src/js/native/` — HTTP Client & Tầng Native Đa Nền Tảng
- Cập nhật `src/js/core/api-client.js`: bổ sung `extractDetailMessage()` hỗ trợ song song định dạng lỗi `{"detail": "..."}` của FastAPI (`backend/app/core/security.py`) và `{"error": {"message": "..."}}`, chuẩn hóa thêm `403`/`404`.
- Tạo `src/js/native/platform.js`: `isNativeAndroid()`, `isWeb()`, `getPlatformName()`, `isNativePlatform()`.
- Tạo `src/js/native/geolocation.js`: `getCurrentPosition()` (Capacitor Geolocation / Web Geolocation), `calculateHaversineMeters()`, cùng bộ giả lập QA `setMockLocation()` / `getMockLocation()` / `clearMockLocation()` qua `sessionStorage`.
- Tạo `src/js/native/share.js`: `shareContent()` (Capacitor Share / Web Share API → fallback tự động Clipboard) và `openExternalMapDirections()` mở chỉ đường Google Maps.

### `src/js/services/` — Dữ liệu Mock & Service Layer Tuần 3
- Mở rộng `src/js/services/mock-data.js`: bảo toàn 100% 7 export Tuần 2, xác thực 13/13 đường dẫn ảnh tồn tại trên đĩa và tọa độ `latitude`/`longitude` thực tế tại Đà Lạt, bổ sung `MOCK_GROUP_INVITE`, `MOCK_CHECKIN_RESPONSE`, `MOCK_NOTIFICATIONS`, `MOCK_EXPLORE_PLACES`.
- Mở rộng `src/js/services/trips.service.js`: bổ sung `getItemCheckinState`, `checkInAtPlace` (Geofencing `<= 300m`, chống check-in trùng `409` lưu bền vững qua `localStorage`), `updateTripManualEdit`, `fetchExplorePlaces`, `applyPlaceToTripDay`.
- Tạo `src/js/services/group.service.js`: `createOrGetInvite`, `joinTripByCode`, `getTripMembers`.
- Tạo `src/js/services/notifications.service.js`: `fetchNotifications`, `markAsRead`, `markAllAsRead`, `resolveScheduleConflict`.

### `src/js/features/`, `src/js/components/`, `src/screens/` & `src/css/`
- **Bản đồ tương tác (`map.html`, `map.css`, `src/js/features/map/map.js`):** Tích hợp `leaflet` + OpenStreetMap / CartoDB Voyager / Esri Imagery (miễn phí, không cần billing key), marker đánh số `L.divIcon`, đường nối `L.polyline`, thanh lọc ngày (`Tất cả`, `Ngày 1..N`), `fitBounds()`, chấm định vị GPS pulsing, chuyển lớp bản đồ, Bottom Card chi tiết + đồng bộ trạng thái Check-in + nút *"Chỉ đường"*.
- **Gom nhóm QR Offline (`group-invite.js`, `itinerary.html`, `home.html`, `modal.css`):** Cài `qrcode` sinh QR PNG cục bộ offline (`data:image/png;base64,...`), mã mời ngắn `TW-DL88`, Sao chép Link (*"Đã sao chép!"*), Chia sẻ qua `share.js`, tab Tham gia nhóm & tự động mở hộp thoại khi có `?join_code=...`.
- **GPS Check-in `<= 300m` (`checkin.js`, `itinerary.js`, `itinerary.html`, `itinerary.css`):** Gắn nút **"Check-in GPS"** / **"Đã Check-in ✓"** + tiến độ thành viên (`X/Y thành viên đã đến`) trên từng điểm đến, khóa chống trùng sau reload, kèm thanh giả lập GPS gần/xa cho Mock Mode.
- **Smart Notice & Resolve Conflict (`notice.js`, `Header.js`, `header.css`, `itinerary.html`, `home.html`):** Badge đếm chưa đọc trên Header, drawer glassmorphism với lọc `Tất cả`/`Chưa đọc`, tương phản màu rõ giữa Chưa đọc & Đã đọc, và nút **"Chấp nhận đổi điểm đến"** cập nhật tức thì trên `itinerary.html` & `map.html`.
- **Sửa lịch trình thủ công & Khám phá văn hóa (`edit-plan.js`, `suggestion.js`, `edit_plan.html`, `suggestion.html`, `edit.css`):** Đổi thứ tự `▲`/`▼`, chỉnh khung giờ, xóa điểm, lưu `PUT /manual-edit`; tìm kiếm & lọc 5 danh mục Explore (`GET /culture/explore`) và thêm/thay thế trực tiếp vào ngày tương ứng.

### `android/`, `tests/` & `README.md`
- Đồng bộ bản build `dist/` mới nhất sang `android/app/src/main/assets/public/` (`npx cap sync android`).
- Bổ sung bộ test tự động Tuần 3 (`test_week3_foundation.mjs`, `test_map_week3.mjs`, `test_group_invite_week3.mjs`, `test_checkin_week3.mjs`, `test_notice_week3.mjs`, `test_e2e_week3_full.mjs`) và báo cáo [`tests/smoke-test-week3.md`](tests/smoke-test-week3.md).
- Cập nhật [`README.md`](README.md) và `README.md` gốc đồng bộ đến hết Tuần 3.

---

## 3. Bằng chứng kiểm thử (Verification)

- **Kiểm thử E2E Tuần 3 (`node tests/test_e2e_week3_full.mjs` trên `vite preview`, `360×800` & `393×852`):**
  - `W3-E2E-01` (Map Leaflet, `8` marker, `4` polyline, định vị GPS): **PASS**
  - `W3-E2E-02` (Group QR offline, `TW-DL88`, Copy/Share, Deep Link `?join_code=` → `4` thành viên): **PASS**
  - `W3-E2E-03` (GPS Check-in `> 300m` chặn `1.586m`, `<= 300m` thành công `4/4`, khóa chống trùng sau reload): **PASS**
  - `W3-E2E-04` (Smart Notice đổi màu Đã đọc & Resolve Conflict cập nhật điểm trong nhà live): **PASS**
  - `W3-E2E-05` (Manual Edit đảo thứ tự/xóa + Explore lọc `Cà phê chill` & thêm điểm → Lưu → `itinerary.html`, CTA không bị `BottomBar` che): **PASS**
  - `W3-E2E-06` (HTTP `429 Rate Limit` hiển thị banner chờ `30 giây`, không crash JS): **PASS**
- **Kiểm thử hồi quy Tuần 2 (`node tests/test_e2e_week2_full.mjs`):** `E2E-01 → E2E-06` **PASS 100%** (bao gồm `401`, `429`, `408 Timeout`, `Network Error`).
- **Kiểm toán toàn bộ 14/14 màn hình (`node tests/audit_week2_full_system.mjs`):** **42/42 viewport checks PASS** (`360×800`, `393×852`, `412×915`), **0 lỗi 404**, **0 lỗi Console JS**, **13/13 ảnh mock tồn tại**, **6/6 màn hình khớp 100% design tokens bản mẫu Figma**.
- **Build & Capacitor Android Sync:** `npm run build` & `npx cap sync android` **PASS** (`exit code = 0`).

---

## 4. Hướng dẫn Reviewer kiểm tra nhanh

### Chạy Mock Mode (không cần Backend)
```powershell
cd frontend
npm install
npm run build
npm run preview
```
Mở `http://localhost:4173/` ở chế độ Mobile (`360×800` hoặc `393×852`) để kiểm thử trọn chuỗi Tuần 1–3:
1. `intro.html` → `login.html` → `plan.html` → `proposal.html` (Tạo lại / Áp dụng) → `itinerary.html`.
2. Trên `itinerary.html`: bấm **"+ Mời"** xem QR offline & Copy/Share; thử thanh **Giả lập GPS** (xa `> 1.000m` vs gần `<= 50m`) để test Check-in `<= 300m`; bấm **chuông Smart Notice** test đọc thông báo & **"Chấp nhận đổi điểm đến"**.
3. Chuyển sang `map.html` (lọc ngày, chạm marker, định vị GPS), `edit_plan.html?tab=manual` (đổi thứ tự/giờ/xóa) và `suggestion.html` (tìm kiếm & lọc danh mục Explore).

### Chuyển sang gọi Backend FastAPI thật
Tạo `frontend/.env.local` (không commit):
```env
VITE_USE_MOCK_API=false
VITE_API_BASE_URL=http://localhost:8000
```
*(Lưu ý Backend: bổ sung `http://localhost:5173,http://localhost:4173,http://localhost,https://localhost,capacitor://localhost` vào `ALLOWED_ORIGINS` trong `backend/.env` và triển khai các router `trip_routes.py`, `culture_routes.py` khớp `frontend/docs/api-contract-frontend.md`.)*

---

## 5. Checklist trước khi Merge

- [x] `npm run build` PASS (`exit code = 0`)
- [x] `npx cap sync android` PASS (`exit code = 0`)
- [x] Toàn bộ `W3-E2E-01 → W3-E2E-06` & hồi quy `E2E-01 → E2E-06` PASS (`0` 404, `0` JS exceptions)
- [x] 14/14 màn hình PASS Responsive ở `360×800`, `393×852`, `412×915` (`42/42` checks)
- [x] Không chỉnh sửa mã nguồn `backend/`, không commit `.env` thật, `dist/`, `node_modules/`
- [x] Đã cập nhật `frontend/README.md`, `frontend/PullRequest.md`, `frontend/tests/smoke-test-week3.md`
- [ ] Kiểm thử thủ công GPS phần cứng & Native Share trên Android Emulator / thiết bị thật (`W3-AND-01 → W3-AND-03` trong `tests/smoke-test-week3.md`)
