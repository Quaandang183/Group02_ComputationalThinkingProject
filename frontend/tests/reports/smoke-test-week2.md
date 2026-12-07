# TripWise Frontend — Báo Cáo Kiểm Thử Smoke Test & Nghiệm Thu Tuần 2

- **Phạm vi:** Tầng Core API (`config.js`, `auth-storage.js`, `api-client.js`), Auth (`login`, `register`, `/me`, `session-sync`), và luồng Core AI Planning (`Generate → Preview → Re-plan Feedback → Apply → Itinerary → Home Sync`).
- **Môi trường kiểm thử tự động:** `vite preview` (trên bản build `dist/` mới nhất) + Headless Chrome CDP tại **2 mobile viewport chuẩn (`393×852` & `360×800`)** + Fault-Injection HTTP Server cục bộ cho các mã lỗi `401` / `429` / `408 Timeout` / `Network Error`.
- **Kịch bản tự động:** `tests/test_e2e_week2_full.mjs` (kèm các suite đơn lẻ `test_auth_flow_week2.mjs`, `test_plan_flow_week2.mjs`, `test_proposal_flow_week2.mjs`, `test_apply_itinerary_home_week2.mjs`).
- **Ngày chạy nghiệm thu:** `2026-11-27`
- **Tổng quan lỗi tự động:** **0 HTTP 404** (`preview404Count: 0`) | **0 JS Console Exceptions** (`consoleExceptionCount: 0`) | **0 Horizontal Overflow** trên toàn bộ màn hình Tuần 2 ở cả `393×852` và `360×800`.

---

## 1. Bảng Kiểm Thử E2E & Biên (Web Preview `393×852` & `360×800`)

| ID | Luồng / Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái (PASS/FAIL/PENDING) | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **E2E-01** | Auth & Phiên đăng nhập (`intro → register → home → profile → login`) | Mở `intro.html`, đăng ký mới trên `register.html` (`QA Reviewer`, `qa.week2@tripwise.vn`), kiểm tra lưu JWT token và điều hướng sang `home.html`; mở `profile.html` xác nhận đồng bộ tên/email; xóa phiên và đăng nhập lại trên `login.html`. | Lưu thành công `tripwise_token` & `tripwise_user`; `home.html` và `profile.html` đồng bộ đúng tên (`QA Reviewer`) và email (`qa.week2@tripwise.vn`); không tràn ngang ở `393×852` & `360×800`. | **PASS** | Đã xác nhận `scrollWidth === innerWidth` trên `intro`, `register`, `login`, `home`, `profile` ở cả 2 viewport (`393` & `360`). |
| **E2E-02** | Validation Form `plan.html` (Trường hợp biên nhập sai) | Submit khi bỏ trống điểm đến, nhập ngày về < ngày đi (`18/12/2026 - 12/12/2026`), bỏ trống ngân sách; sau đó nhập ngân sách quá thấp (`50.000 VNĐ < 200.000 VNĐ`). | Chặn gửi form, giữ nguyên trang `plan.html`, hiển thị đủ lỗi chi tiết từng trường (`#errPlanDestination`, `#errPlanDates`, `#errPlanBudget`), giao diện lỗi không gây tràn khung ngang. | **PASS** | Thông báo rõ ràng bằng tiếng Việt; `scrollWidth === innerWidth` ở cả `393×852` và `360×800` khi hiện lỗi. |
| **E2E-03** | Generate → Preview (`plan.html → proposal.html`) | Nhập kế hoạch hợp lệ (`Đà Lạt, Lâm Đồng`, `12/12/2026 - 14/12/2026`, `2.500.000 VNĐ/người`), bấm Tạo lịch trình. | Hiện Loading overlay (`#planAiLoadingOverlay.active`), điều hướng `proposal.html?trip_id=...`, render đủ `% Match`, 6 mục ngân sách, cảnh báo khả thi, checklist, tab ngày và timeline thẻ địa điểm; không tràn ngang. | **PASS** | Quan sát: `91% Hợp gu bạn`, `DRAFT · Bản 1`, `6` hạng mục ngân sách, `2` cảnh báo khả thi, `4` mục checklist, `3` ngày, `3` thẻ Ngày 1; `noOverflow` 393 & 360. |
| **E2E-04** | AI Re-planning Loop (`proposal.html` → `replan-feedback`) | Bấm *"Tạo kế hoạch khác"* (`#btnOpenReplanModal`), chọn 2 chip lý do (`Phòng chưa đủ rộng`, `Không gian chưa chill`), nhập ghi chú tùy chỉnh và gửi. | Hiện Loading AI (`#proposalAiLoadingOverlay.active`), cập nhật ngay phương án mới (`DRAFT · Bản 2`, `% Match` & lịch trình mới + toast tóm tắt thay đổi), không tràn ngang ở cả 2 viewport. | **PASS** | Quan sát: chuyển từ `Bản 1` (`91%`) → `DRAFT · Bản 2` (`96% Hợp gu bạn`), cập nhật điểm đến Ga Đà Lạt / Bảo tàng Lâm Đồng / Túi Mơ To; `noOverflow` 393 & 360. |
| **E2E-05** | Apply → Itinerary → Home Sync (`DRAFT → ACTIVE`) | Bấm *"Áp dụng lịch trình"* (`#btnApplyProposal`) → sang `itinerary.html?trip_id=...`; chuyển sang Ngày 2, tick 1 mục checklist và reload trang; mở `home.html` kiểm tra đồng bộ thẻ chuyến đi. | `itinerary.html` hiển thị badge `ACTIVE`, đổi ngày mượt giữa Ngày 1 & Ngày 2, checklist giữ nguyên `1/4 đã chuẩn bị` sau khi reload; `home.html` hiển thị đúng thẻ `Chuyến đi đang áp dụng (ACTIVE)` gắn link `./itinerary.html?trip_id=...`; không tràn ngang. | **PASS** | Đã kiểm chứng full chuỗi sau khi replan `Bản 2` → Apply → Reload checklist → Sync `home.html` ở cả `393×852` và `360×800`. |
| **E2E-06** | Xử lý lỗi HTTP `429` / `401` / `408 Timeout` / `Network Error` | Bật Real API mode (`tripwise_use_mock_api=false`), trỏ sang Fault-Injection server trả về lần lượt: `429 Rate Limit`, cổng đóng (`Network Error`), treo kết nối (`timeoutMs: 200`), và `401 Unauthorized`. | - `429`: đóng overlay, hiện banner thân thiện nhắc chờ `30 giây`, không crash.<br>- `Network Error`: hiện banner mất kết nối máy chủ.<br>- `Timeout`: `AbortController` trả `ApiError(408, TIMEOUT)`.<br>- `401`: xóa `tripwise_token`, redirect về `login.html` và hiện thông báo hết phiên (`#authFeedbackBanner`). | **PASS** | Toàn bộ 4 nhánh lỗi đều PASS, `consoleExceptionCount: 0`, không trắng trang hay treo Loading overlay; `noOverflow` 393 & 360. |

---

## 2. Build Vite & Đồng Bộ Capacitor Android

| ID | Luồng / Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái (PASS/FAIL/PENDING) | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **BUILD-01** | Production Build (`npm run build`) | Chạy `npm.cmd run build` tại `frontend/`. | Exit code = `0`, build sạch toàn bộ 14 màn hình HTML, CSS 3 tầng và 10 chunk JS Tuần 2 vào `dist/`. | **PASS** | `✓ 41 modules transformed`, `✓ built in 470ms`, exit code `0`. |
| **CAP-01** | Đồng bộ Capacitor Android (`npx cap sync android`) | Chạy `npx.cmd cap sync android` và kiểm tra `android/app/src/main/assets/public/`. | Exit code = `0`; đủ 14 màn hình HTML và đầy đủ bundle JS/CSS Tuần 2 (`tripPlan`, `tripProposal`, `tripItinerary`, `tripHome`, `trips.service`, `mock-data`, `authLogin`, `authRegister`, `session-sync`, `auth.service`). | **PASS** | `Sync finished in 0.229s`; xác nhận 14 file HTML & 10 chunk JS mới nhất trong `android/app/src/main/assets/public/`. |
| **CAP-02** | Cấu hình Cleartext HTTP & Mock Offline APK | Kiểm tra `android/app/src/main/AndroidManifest.xml` và `src/js/core/config.js`. | Có `<uses-permission android:name="android.permission.INTERNET" />`, `android:usesCleartextTraffic="true"` cho FastAPI LAN (`http://<IP-LAN>:8000`); mặc định `isMockApiEnabled() === true` để APK demo mượt khi chưa bật Backend. | **PASS** | Đã kiểm tra trực tiếp `AndroidManifest.xml` dòng 6 & 41 và `config.js` dòng 99–116. |

---

## 3. Hạng Mục Kiểm Thử Trên Android Emulator / Thiết Bị Thật

| ID | Luồng / Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái (PASS/FAIL/PENDING) | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **AND-01** | Khởi chạy APK & Demo Offline (Mock Mode) | Cài APK lên Android Emulator / điện thoại thật khi chưa bật FastAPI, chạy trọn luồng `intro → login → plan → proposal → replan → apply → itinerary → home`. | Ứng dụng mở mượt, ảnh & font hiển thị đầy đủ, toàn bộ luồng Tuần 2 hoạt động ổn định bằng dữ liệu Mock chuẩn Contract. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Chưa có thiết bị/Emulator vật lý trong phiên CI cục bộ. |
| **AND-02** | Bàn phím ảo & Cuộn trang trên Mobile thật | Chạm nhập liệu trên `login.html`, `register.html`, `plan.html` và modal phản hồi `proposal.html` khi bàn phím Android mở lên. | Không bị bàn phím che khuất nút Submit, không giật layout hay vỡ thanh Bottom Navigation. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Cần kiểm tra bằng thao tác chạm tay trên Android. |
| **AND-03** | Nút Back vật lý & Điều hướng Android WebView | Bấm nút Back hệ thống Android giữa `home → plan → proposal → itinerary`. | Điều hướng lùi màn hình mượt, không thoát app đột ngột hoặc kẹt trạng thái modal/loading. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Cần kiểm tra trên Android Emulator/Thiết bị thật. |
| **AND-04** | Kết nối FastAPI thật qua LAN / Emulator (`10.0.2.2:8000`) | Tắt Mock Mode (`VITE_USE_MOCK_API=false` hoặc `localStorage`), trỏ `http://10.0.2.2:8000` (Emulator) hoặc `http://<IP-LAN>:8000` (máy thật cùng Wi-Fi) khi Backend FastAPI sẵn sàng. | Gọi thành công `POST /api/v1/auth/login`, `POST /api/v1/trips/generate`, `POST /replan-feedback`, `POST /apply` không bị lỗi CORS hay chặn Cleartext HTTP. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Phụ thuộc thời điểm hoàn thiện Backend FastAPI & chạy thử trên máy thật. |

---

## 4. Hướng Dẫn Chuyển Từ Mock Mode Sang FastAPI Thật

Có 2 cách chuyển đổi linh hoạt (không cần sửa mã nguồn JS):

1. **Qua file môi trường `.env.local` (trước khi `npm run dev` hoặc `npm run build`):**
   ```env
   VITE_USE_MOCK_API=false
   # Web local: http://localhost:8000
   # Android Emulator: http://10.0.2.2:8000
   # Điện thoại Android thật (cùng Wi-Fi LAN): http://192.168.x.x:8000
   VITE_API_BASE_URL=http://192.168.1.10:8000
   ```
   Sau đó chạy lại `npm run build && npx cap sync android` để đóng gói vào Android.

2. **Chuyển nóng lúc runtime (Chrome DevTools / Android WebView Inspector — không cần build lại):**
   ```js
   localStorage.setItem('tripwise_use_mock_api', 'false');
   localStorage.setItem('tripwise_api_base_url', 'http://192.168.1.10:8000');
   location.reload();
   ```
   Để quay lại Mock Mode demo độc lập:
   ```js
   localStorage.setItem('tripwise_use_mock_api', 'true');
   location.reload();
   ```
