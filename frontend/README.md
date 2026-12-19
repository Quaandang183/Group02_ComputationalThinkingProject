# TripWise Frontend

Giao diện di động (Mobile-first `393px`, tương thích `360px`–`430px`) cho ứng dụng lập kế hoạch du lịch thông minh **TripWise**, xây dựng bằng **HTML5 / CSS3 (kiến trúc 3 tầng) / JavaScript ES Modules**, đóng gói bằng **Vite Multi-Page App (MPA)** và **Capacitor Android**.

> **Trạng thái hiện tại:** **Hoàn thiện & Nghiệm thu toàn hệ thống (`FE-01` → `FE-04`, Real API Mode & Mobile Optimization)** — đủ **16/16 màn hình** Responsive Mobile (`360×800`, `393×852`, `412×915`), bao gồm 2 trang pháp lý `terms.html` & `privacy.html`, cô lập cache theo từng tài khoản, hành trình toàn chuyến đi (`meeting_point`, chặng đi/về qua đêm, lưu trú, trạng thái đặt chỗ), **TripWise AI Assistant ngay trong Lịch trình**, đồng bộ Check-in / Checklist / Booking, phân quyền RBAC Smart Notice (`OWNER`/`MEMBER`), **Khám phá độc lập + phân trang (`limit`/`offset`/`has_more`) + debounce `380ms`**, **Ngân sách 6 nhóm chi & biểu đồ Donut động**, **Chia tiền nhóm & Tối giản công nợ + Quyết toán thật**, **Xuất PDF A4 tiếng Việt**, cùng tối ưu dung lượng ảnh (`26,43 MB → 3,53 MB`) cho Capacitor Android.

---

## 1. Công nghệ & Cấu trúc thư mục

- **Frontend Core:** HTML5, CSS3 (3-Tier Modular CSS), Vanilla JavaScript (ES Modules)
- **Thư viện bản đồ, QR & PDF Offline:** `leaflet` (OpenStreetMap / Esri — miễn phí, không cần billing key), `qrcode` (sinh mã QR cục bộ) & `pdfmake` (xuất PDF A4 tiếng Việt Unicode chuẩn offline)
- **Bundler:** Vite 8 (Multi-Page App, `base: './'`)
- **Mobile Native Wrapper:** Capacitor 8 Android (`appId: com.tripwise.app`, `webDir: dist`)

```text
frontend/
├── index.html                           # Entry point tự động chuyển hướng sang src/screens/auth/intro.html
├── vite.config.js                       # Cấu hình Vite Multi-Page (16 screens) & copy static runtime assets
├── capacitor.config.ts                  # Cấu hình Capacitor Android (TypeScript chuẩn Capacitor 8)
├── capacitor.config.json                # Cấu hình Capacitor tương thích ngược
├── package.json                         # Scripts chạy Web Dev, Build, Preview & Android Sync
├── .env.example                         # Mẫu biến môi trường (VITE_API_BASE_URL, VITE_USE_MOCK_API)
├── .gitignore                           # Loại trừ node_modules, dist, .vite, .env & file build tạm
├── README.md                            # Tài liệu hướng dẫn chính (file này)
├── docs/                                # Tài liệu kỹ thuật bàn giao
│   ├── frontend-ui-inventory.md         # Kiểm kê giao diện, design tokens & ma trận responsive
│   └── api-contract-frontend.md         # Hợp đồng API chuẩn hóa Auth + Core AI Planning + Tuần 3
├── src/
│   ├── css/                             # Kiến trúc CSS 3 tầng (Modular CSS)
│   │   ├── base.css                     # Tầng 1: Biến :root, Safe-Area, reset, font, khung mobile 393px
│   │   ├── components/                  # Tầng 2: bottom-bar.css, button.css, header.css, index.css, loved-modal.css, modal.css, ui-state.css
│   │   └── pages/                       # Tầng 3: auth.css, legal.css, budget.css, edit.css, home.css, itinerary.css, map.css, plan.css, profile.css
│   ├── js/                              # Kiến trúc JavaScript phân lớp (Layered JS)
│   │   ├── core/                        # Lõi giao tiếp & cấu hình: config.js, api-client.js, auth-storage.js, router.js, storage.js
│   │   ├── services/                    # Service & Mock Data: mock-data.js, auth.service.js, trips.service.js, group.service.js, notifications.service.js, expenses.service.js
│   │   ├── features/                    # Controller theo màn hình & miền nghiệp vụ
│   │   │   ├── account/                 # profile.js (hồ sơ, gu du lịch, lịch sử đồng bộ), delete-account.js (khóa xác nhận "XÓA")
│   │   │   ├── auth/                    # login.js, register.js, session-sync.js
│   │   │   ├── finance/                 # budget.js (6 nhóm chi + SVG Donut động), expenses.js (chi tiêu nhóm + tối giản công nợ)
│   │   │   ├── map/                     # map.js (Leaflet + OpenStreetMap + Marker đánh số + Polyline + Định vị GPS)
│   │   │   ├── notifications/           # notice.js (Smart Notice badge, Đã đọc/Chưa đọc, Resolve Conflict)
│   │   │   └── trips/                   # plan.js, proposal.js, itinerary.js, home.js, group-invite.js, checkin.js, edit-plan.js, suggestion.js, assistant.js (AI chat panel), logistics-renderer.js, export.js (Dual-Mode PDF)
│   │   ├── components/                  # Logic dùng lại: Header.js, BottomBar.js, LovedModal.js, ui-state.js (Loading/Empty/Error/Offline/Keyboard)
│   │   └── native/                      # Tích hợp Capacitor & thiết bị: platform.js, geolocation.js, share.js (shareOrDownloadPdf), capacitor-bridge.js, safe-area.js
│   ├── screens/                         # 16 màn hình HTML chia theo 4 cụm nghiệp vụ
│   │   ├── auth/                        # intro.html, login.html, register.html, terms.html, privacy.html
│   │   ├── trip/                        # home.html, plan.html, proposal.html, itinerary.html, edit_plan.html, suggestion.html, map.html
│   │   ├── finance/                     # budget.html, spending.html
│   │   └── account/                     # profile.html, delete_account.html
│   └── images/                          # Kho tài nguyên hình ảnh tập trung duy nhất (61 tệp, không trùng lặp)
│       ├── avatars/                     # Ảnh đại diện người dùng & logo thương hiệu TripWise (9 tệp)
│       ├── backgrounds/                 # Ảnh nền hoa văn văn hóa (`auth/`), `white_bg.png` (11 màn hình còn lại) & nền bản đồ (9 tệp)
│       ├── destinations/                # Ảnh các địa điểm du lịch, quán ăn & danh lam thắng cảnh (13 tệp)
│       └── icons/                       # Hệ thống biểu tượng giao diện SVG sắc nét (30 tệp)
├── android/                             # Native Android project (Capacitor)
├── dist/                                # Thư mục build production của Vite (KHÔNG chỉnh tay, không commit)
└── tests/                               # Bộ script kiểm thử tự động & báo cáo Smoke Test phân theo tuần
    ├── README.md                        # Hướng dẫn chạy kiểm thử cho từng tuần
    ├── week1/                           # 10 script kiểm tra cấu trúc, asset, CSS, liên kết & audit Tuần 1
    ├── week2/                           # 6 script kiểm thử Auth, Core AI Planning & E2E Tuần 2
    ├── week3/                           # 7 script kiểm thử Map, Group QR, Check-in, Smart Notice, Pháp lý & E2E Tuần 3
    ├── week4/                           # test_e2e_week4_full.mjs (tổng kiểm thử Tuần 1→4 + 48 viewport checks trên 16 màn hình)
    └── reports/                         # smoke-test-week1..4.md, full-system-audit-w1-w4.md, audit-results-week1.json
```

---

## 2. Yêu cầu môi trường

- **Chạy Web Dev, Preview & Build:**
  - [Node.js LTS](https://nodejs.org/) (v18+ khuyến nghị) đi kèm `npm`.
- **Build & chạy ứng dụng Android (APK):**
  - [Android Studio](https://developer.android.com/studio) (đi kèm Android SDK & Emulator).
  - **JDK 17+** và thiết lập biến môi trường `ANDROID_HOME` (ví dụ `C:\Users\<USER>\AppData\Local\Android\Sdk`).

---

## 3. Cài đặt & Chạy Web Dev / Preview (Windows CMD / PowerShell)

```powershell
# 1. Di chuyển vào thư mục frontend
cd C:\Users\USER2\Group02_ComputationalThinkingProject\frontend

# 2. Cài đặt dependencies
npm install

# 3. Khởi chạy Vite Dev Server (hỗ trợ truy cập qua LAN với --host)
npm run dev
```

> **Lưu ý PowerShell:** Nếu Windows chặn chạy `npm.ps1` do Execution Policy, dùng `npm.cmd run dev` (hoặc `npx.cmd`) hoặc chạy trên **Command Prompt (CMD)**.

- **Địa chỉ mặc định (Dev):** `http://localhost:5173/` (tự động điều hướng sang `src/screens/auth/intro.html`).
- **Build production (`dist/`):**
  ```powershell
  npm run build
  ```
- **Xem trước bản build production (`dist/`):**
  ```powershell
  npm run preview
  ```
  *(Mặc định chạy tại `http://localhost:4173/`)*

### Danh sách 16 màn hình

| Nhóm | Màn hình | Đường dẫn (Vite Dev `5173`) | Chức năng chính (Tuần 1 → Tuần 3) |
| :--- | :--- | :--- | :--- |
| **Auth** | Giới thiệu (Mặc định) | `/src/screens/auth/intro.html` | Điểm vào mặc định |
| **Auth** | Đăng nhập / Đăng ký | `/src/screens/auth/login.html` · `register.html` | JWT Auth, validation, thông báo `401` hết phiên, bảo toàn draft khi xem trang pháp lý |
| **Auth** | Điều khoản / Bảo mật | `/src/screens/auth/terms.html` · `privacy.html` | 2 trang pháp lý TripWise đồng bộ khung Mobile & glassmorphism, mục lục cuộn mượt |
| **Trip** | Trang chủ | `/src/screens/trip/home.html` | Đồng bộ user (`/me`), thẻ chuyến `ACTIVE`, **Nhập mã mời nhóm (`?join_code=`)**, **Smart Notice** |
| **Trip** | Lập kế hoạch | `/src/screens/trip/plan.html` | Form validation chặt, stepper số người, `POST /trips/generate` |
| **Trip** | Đề xuất AI & Re-plan | `/src/screens/trip/proposal.html` | Preview `% Match`, 6 mục ngân sách, cảnh báo, `POST /replan-feedback`, `POST /apply` |
| **Trip** | Lịch trình chính thức | `/src/screens/trip/itinerary.html` | Chuyến `ACTIVE`, checklist, **Gom nhóm QR Offline**, **GPS Check-in `<= 300m`**, **Smart Notice đổi điểm**, **Xuất PDF A4 tiếng Việt** |
| **Trip** | Bản đồ lộ trình | `/src/screens/trip/map.html` | **Leaflet + OpenStreetMap/Esri**, marker đánh số `L.divIcon`, Polyline, lọc ngày, định vị GPS & chỉ đường |
| **Trip** | Tinh chỉnh / Khám phá | `/src/screens/trip/edit_plan.html` · `suggestion.html` | **Sửa thủ công** (đổi thứ tự `▲`/`▼`, giờ, xóa, `PUT /manual-edit`) & **Explore văn hóa** (`GET /culture/explore`) |
| **Finance** | Ngân sách / Chi tiêu | `/src/screens/finance/budget.html` · `spending.html` | **Ngân sách 6 nhóm chi + SVG Donut động**, **Chia tiền lẻ chính xác VNĐ**, **Tối giản công nợ & Settle** đồng bộ 2 chiều |
| **Account** | Hồ sơ / Xóa tài khoản | `/src/screens/account/profile.html` · `delete_account.html` | Sửa hồ sơ & gu du lịch (`PUT /me`), **Lịch sử chuyến đi** (`DRAFT`/`ACTIVE`/`COMPLETED`), Đăng xuất & **Xóa tài khoản** (`DELETE /me`, khóa `"XÓA"`) |

### Tài khoản test mẫu (Mock Mode & Demo bảo vệ)
- **Email:** `linh.nguyen@tripwise.vn` | **Mật khẩu:** `TripWise@2026`
- **Chuyến đi mẫu:** *"Trốn phố về rừng Đà Lạt"* (`Đà Lạt, Lâm Đồng`, mã mời nhóm `TW-DL88`).
- Xem kịch bản trình diễn chi tiết tại [`../docs/demo-script.md`](../docs/demo-script.md).

---

## 4. Chế độ Mock Mode vs Kết nối FastAPI thật

Frontend mặc định bật **Mock Mode** (`VITE_USE_MOCK_API=true`) sử dụng dữ liệu chuẩn schema trong `src/js/services/mock-data.js` để có thể chạy Web Preview hoặc APK Android demo độc lập ngay cả khi chưa khởi chạy server FastAPI.

### Cách 1: Cấu hình qua file `.env.local` (trước khi `dev` / `build`)
Sao chép `.env.example` thành `.env.local` (**không commit file `.env.local`**):

```env
# false = gọi FastAPI thật | true = chạy Mock Mode độc lập
VITE_USE_MOCK_API=false

# Chọn đúng địa chỉ Backend FastAPI (KHÔNG có /api/v1 ở cuối):
# - Web trên cùng máy: http://localhost:8000
# - Android Emulator:  http://10.0.2.2:8000
# - Máy Android thật cùng Wi-Fi LAN: http://192.168.x.x:8000
VITE_API_BASE_URL=http://localhost:8000
```

Sau khi đổi `.env.local`, chạy lại `npm run android:build` nếu cần đóng gói sang Android.

### Cách 2: Chuyển nóng lúc runtime (không cần build lại)
Mở Console (Chrome DevTools hoặc Android WebView Inspector):

```js
// Chuyển sang gọi FastAPI thật qua IP LAN
localStorage.setItem('tripwise_use_mock_api', 'false');
localStorage.setItem('tripwise_api_base_url', 'http://192.168.1.10:8000');
location.reload();

// Quay lại Mock Mode demo offline
localStorage.setItem('tripwise_use_mock_api', 'true');
location.reload();
```

---

## 5. Đồng bộ & Build Android (Capacitor)

```powershell
# Build Vite (dist/) và đồng bộ toàn bộ web assets sang android/
npm run android:build
# (Tương đương: npm run build && npx cap sync android)

# Chỉ đồng bộ lại khi dist/ đã có sẵn
npm run cap:sync

# Mở dự án android/ bằng Android Studio để chạy trên Emulator hoặc thiết bị thật
npx cap open android
```

### Build file APK Debug bằng Gradle (khi máy đã cài JDK 17+ & Android SDK)

```powershell
cd android
.\gradlew.bat assembleDebug
```

File APK đầu ra: `android\app\build\outputs\apk\debug\app-debug.apk`.

> **Cấu hình mạng Android:** `android/app/src/main/AndroidManifest.xml` đã cấu hình sẵn quyền `android.permission.INTERNET` và `android:usesCleartextTraffic="true"` để gọi mượt FastAPI nội bộ (`http://10.0.2.2:8000` hoặc `http://<IP-LAN>:8000`) trong giai đoạn phát triển/demo.

---

## 6. Kiểm thử tự động (QA Scripts)

```powershell
# 1. Kiểm tra liên kết, hình ảnh & audit Tuần 1
python tests/week1/verify_images_paths.py
python tests/week1/check_links.py
python tests/week1/w1_checklist_audit.py

# 2. Chạy full luồng E2E Tuần 2 (E2E-01 → E2E-06, bao gồm 401/429/Timeout trên 393x852 & 360x800)
node tests/week2/test_e2e_week2_full.mjs

# 3. Chạy kiểm thử nền tảng, nhóm, pháp lý & full E2E Tuần 3 (W3-E2E-01 → W3-E2E-06)
node tests/week3/test_week3_foundation.mjs
node tests/week3/test_group_invite_week3.mjs
node tests/week3/test_legal_pages.mjs
node tests/week3/test_e2e_week3_full.mjs

# 4. Chạy tổng kiểm thử E2E Tuần 4 (Tuần 1 → Tuần 4 + 48 viewport checks trên 16/16 màn hình)
node tests/week4/test_e2e_week4_full.mjs
```

Xem hướng dẫn chi tiết tại `tests/README.md`, báo cáo Smoke Test tại `tests/reports/smoke-test-week1..4.md`, tổng duyệt 5 vòng tại `tests/reports/full-system-audit-w1-w4.md` và báo cáo nghiệm thu bàn giao `FE-01` → `FE-04` tại `tests/reports/frontend-handover-report.md`.

---

## 7. Xử lý nhanh các lỗi thường gặp

1. **Cổng `5173` / `4173` đang bị chiếm (`EADDRINUSE`):**
   - Tắt terminal cũ (`Ctrl + C`) hoặc chạy đổi cổng: `npx vite --port 5174`.
2. **Gọi FastAPI từ Web Vite hoặc điện thoại Android thật bị lỗi CORS / `Không thể kết nối tới máy chủ TripWise`:**
   - Kiểm tra máy tính & điện thoại có cùng mạng Wi-Fi LAN; khởi chạy FastAPI với `--host 0.0.0.0 --port 8000`; mở tường lửa Windows cho cổng `8000`; và đặt `VITE_API_BASE_URL=http://<IP-LAN>:8000` (không dùng `localhost`).
   - **Lưu ý CORS phía Backend (`backend/.env` → `ALLOWED_ORIGINS`):** cần bổ sung các origin của Vite & Capacitor Android (`http://localhost:5173,http://localhost:4173,http://localhost,https://localhost,capacitor://localhost`) bên cạnh `http://localhost:3000`.
3. **Gặp lỗi HTTP `401` hoặc `429` khi gọi Backend thật:**
   - `401`: `api-client.js` tự động đọc cả định dạng `{"detail": "..."}` của FastAPI lẫn `{"error": {"message": "..."}}`, xóa token cũ, chuyển về `login.html` và hiện thông báo hết phiên.
   - `429`: UI tự động đóng Loading overlay và hiện thông báo nhắc người dùng chờ trước khi thử lại.
4. **Lỗi 404 hình ảnh/CSS hoặc giao diện cũ trên Android WebView:**
   - Chạy lại `npm run android:build` (`npm run build && npx cap sync android`), trong Android Studio chọn **Build → Clean Project**, gỡ app cũ trên Emulator/máy thật rồi chạy lại.
