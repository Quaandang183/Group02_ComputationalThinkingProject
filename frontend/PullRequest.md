# Pull Request — Hoàn Thiện Mốc Tuần 2 (TripWise Frontend: API Contract, Auth & Core AI Planning)

- **Tiêu đề PR:** `feat(frontend): complete Week 2 API contract, auth session, core AI planning E2E & Android sync`
- **Nhánh nguồn → Nhánh đích:** `frontend` → `main`

---

## 1. Tóm tắt mục tiêu & phạm vi hoàn thành (Tuần 1 + Tuần 2)

Pull Request này hoàn thiện toàn bộ mốc **Tuần 2 Frontend** trên nền tảng **Tuần 1** (14 màn hình Mobile-first, CSS 3 tầng, Vite MPA & Capacitor Android), giúp ứng dụng **TripWise** vận hành trọn vẹn luồng nghiệp vụ chính từ đăng nhập đến lập kế hoạch AI, phản hồi tái lập kế hoạch, áp dụng lịch trình chính thức và đồng bộ trang chủ — hoạt động mượt ở cả **Mock Mode** (demo độc lập/APK offline) và sẵn sàng kết nối **FastAPI thật** qua biến môi trường hoặc `localStorage`.

---

## 2. Danh sách thay đổi chính theo từng module

### `docs/` — Hợp đồng API & Kiểm kê UI
- Tạo [`docs/api-contract-frontend.md`](docs/api-contract-frontend.md): chuẩn hóa schema Request/Response/Error cho Auth (`register`, `login`, `me`, `logout`) và Core AI Planning (`generate`, `replan-feedback`, `apply`, `get/list trips`).
- Giữ nguyên đồng bộ [`docs/frontend-ui-inventory.md`](docs/frontend-ui-inventory.md) từ Tuần 1.

### `src/js/core/` — Tầng HTTP Client, Cấu hình & Lưu trữ phiên
- Tạo `src/js/core/config.js`: hỗ trợ cấu hình `VITE_API_BASE_URL`, `VITE_USE_MOCK_API`, tự nhận diện Android Emulator (`10.0.2.2:8000`) và cho phép override qua `localStorage` để đổi IP LAN khi test thiết bị Android thật.
- Tạo `src/js/core/auth-storage.js`: quản lý thống nhất JWT token (`tripwise_token`) và thông tin người dùng (`tripwise_user`).
- Tạo `src/js/core/api-client.js`: HTTP client dùng chung tích hợp `AbortController` timeout (`DEFAULT_TIMEOUT_MS = 10s`, `AI_TIMEOUT_MS = 35s`), chống bấm gửi trùng lặp (in-flight deduplication), tự động gắn `Authorization: Bearer <token>`, và chuẩn hóa xử lý lỗi `401` (xóa phiên & chuyển về `login.html` kèm thông báo), `400`/`422`, `429` (thông báo chờ thân thiện), `5xx`, `408 Timeout` và `Network Error`.

### `src/js/services/` — Mock Data chuẩn Contract & Service Layer
- Tạo `src/js/services/mock-data.js`: dữ liệu mẫu chuẩn 100% schema (`MOCK_GENERATED_TRIP_DRAFT`, `MOCK_REPLANNED_TRIP_DRAFT`, `MOCK_APPLIED_TRIP_ACTIVE`, `MOCK_TRIPS_LIST`, ...), 11/11 đường dẫn ảnh xác thực tồn tại trong `src/images/`.
- Cập nhật `src/js/services/auth.service.js`: nối `login`, `register`, `fetchMe`, `logout` (hỗ trợ song song Mock Mode và FastAPI thật).
- Tạo `src/js/services/trips.service.js` (và đồng bộ alias `trip.service.js`): nối `generateTripPlan`, `replanTripWithFeedback`, `applyTripPlan`, `getTripDetail`, `getActiveTripOrById`, `listTrips`.

### `src/js/features/` — Controller màn hình Auth & Core AI Planning
- `src/js/features/auth/{login.js, register.js, session-sync.js}`: validation form đăng nhập/đăng ký, hiển thị thông báo hết phiên `401`, đồng bộ tên/email/avatar lên `home.html` & `profile.html`, sửa lỗi chuyển hướng đăng xuất về `../auth/login.html`.
- `src/js/features/trips/plan.js`: validation chặt điểm đến, ngày đi/về (`end_date >= start_date`), số người (`>= 1`), ngân sách (`>= 200.000 VNĐ/người`), prefill `?destination=...`, overlay AI Loading và chống submit trùng lặp.
- `src/js/features/trips/proposal.js`: render động `% Hợp gu`, tóm tắt vé, phân bổ **6 hạng mục ngân sách**, cảnh báo khả thi (`feasibility_warnings`), checklist tương tác, timeline kèm `cultural_note`; nối modal **"Tạo kế hoạch khác"** (`POST /replan-feedback`) và nút **"Áp dụng lịch trình"** (`POST /apply`).
- `src/js/features/trips/itinerary.js`: render động chuyến đi `ACTIVE`, chuyển đổi ngày, checklist lưu bền vững trong `localStorage`, truyền `?trip_id=...` sang `edit_plan.html`, `map.html`, `budget.html`, `suggestion.html`.
- `src/js/features/trips/home.js`: đồng bộ thẻ `.upcoming-trip-card` & BottomBar với chuyến đi `ACTIVE` gần nhất, gắn điều hướng thẻ điểm đến gợi ý sang `./plan.html?destination=...`.

### `src/screens/` & `src/css/`
- Cập nhật `login.html`, `register.html`, `home.html`, `profile.html`, `plan.html`, `proposal.html`, `itinerary.html` cùng `src/css/pages/{plan.css, itinerary.css}` giữ nguyên 100% design tokens Figma gốc (đã đối chiếu với bản mẫu).
- Giữ nguyên 14/14 màn hình trong cấu trúc chuẩn `src/screens/{auth,trip,finance,account}/` và CSS 3 tầng không trùng lặp `<link>`.

### `android/` & `tests/`
- Cập nhật `android/app/src/main/AndroidManifest.xml` với `android:usesCleartextTraffic="true"` và `INTERNET`; đồng bộ đầy đủ web assets mới nhất vào `android/app/src/main/assets/public/` qua `npx cap sync android`.
- Bổ sung bộ kiểm thử tự động `tests/test_e2e_week2_full.mjs`, `tests/audit_week2_full_system.mjs` và báo cáo nghiệm thu `tests/smoke-test-week2.md`.
- Cập nhật `README.md` theo trạng thái hoàn chỉnh Tuần 2.

---

## 3. Bằng chứng kiểm thử (Verification)

- **Kiểm thử E2E Tuần 2 (`node tests/test_e2e_week2_full.mjs` trên `vite preview`):**
  - `E2E-01` (Auth `intro → register → home → profile → login`): **PASS**
  - `E2E-02` (Validation `plan.html`: trống điểm đến, ngày về < ngày đi, ngân sách rỗng/thấp): **PASS**
  - `E2E-03` (`Generate → Loading → Proposal Preview`: `% Match`, 6 mục ngân sách, 2 cảnh báo, 4 checklist, 3 ngày): **PASS**
  - `E2E-04` (`Re-planning Loop`: chọn chip lý do + ghi chú → `DRAFT · Bản 2`, `96% Hợp gu`): **PASS**
  - `E2E-05` (`Apply → Itinerary ACTIVE → đổi ngày & reload checklist → Home sync`): **PASS**
  - `E2E-06` (`HTTP 429`, `Network Error`, `408 Timeout`, `401` xóa phiên & redirect `login.html`): **PASS**
- **Kiểm toán toàn hệ thống 14/14 màn hình (`node tests/audit_week2_full_system.mjs`):**
  - **42/42 viewport checks PASS** (`360×800`, `393×852`, `412×915` — `scrollWidth === innerWidth` trên đủ 14 màn hình).
  - **0 lỗi HTTP 404** | **0 lỗi Console JS** | **0 ảnh vỡ** (`11/11` ảnh trong `mock-data.js` tồn tại trên đĩa).
  - **Đối chiếu bản mẫu `[PATH]`:** 60/60 tệp ảnh khớp 1-1; 6/6 màn hình đại diện khớp 100% design tokens (`#0b8457`, `#1e3f20`, `#f8f7f2`).
- **Build & Capacitor Android Sync:**
  - `npm run build`: **PASS** (exit code `0`, `41 modules transformed`).
  - `npx cap sync android`: **PASS** (exit code `0`, đủ 14 màn hình HTML & 10 chunk JS Tuần 2 trong `android/app/src/main/assets/public/`).

---

## 4. Hướng dẫn Reviewer chạy & kiểm tra nhanh

### Chạy Mock Mode (không cần Backend)
```powershell
cd frontend
npm install
npm run build
npm run preview
```
Mở `http://localhost:4173/` (bật DevTools Mobile `393×852` hoặc `360×800`) để đi trọn luồng `Intro → Register/Login → Plan → Proposal → Tạo kế hoạch khác → Áp dụng lịch trình → Itinerary → Home`.

### Chuyển sang gọi Backend FastAPI thật
Tạo `frontend/.env.local` (từ `.env.example`):
```env
VITE_USE_MOCK_API=false
VITE_API_BASE_URL=http://localhost:8000
```
Hoặc chuyển nóng trong DevTools Console:
```js
localStorage.setItem('tripwise_use_mock_api', 'false');
localStorage.setItem('tripwise_api_base_url', 'http://<IP-LAN>:8000');
location.reload();
```

---

## 5. Checklist trước khi Merge

- [x] `npm run build` PASS (`exit code = 0`)
- [x] `npx cap sync android` PASS (`exit code = 0`)
- [x] `E2E-01` → `E2E-06` PASS 100% trên `vite preview` (`393×852` & `360×800`)
- [x] 14/14 màn hình PASS Responsive ở `360×800`, `393×852`, `412×915` (`0` 404, `0` Console JS error)
- [x] Cập nhật đầy đủ `README.md`, `PullRequest.md`, `tests/smoke-test-week2.md`, `docs/api-contract-frontend.md`
- [x] Không commit file `.env` / `.env.local`, `dist/`, `node_modules/` hay API key bí mật
- [ ] Kiểm tra thủ công APK (`app-debug.apk`) trên Android Emulator / thiết bị thật (4 mục `PENDING` trong `tests/smoke-test-week2.md`)
