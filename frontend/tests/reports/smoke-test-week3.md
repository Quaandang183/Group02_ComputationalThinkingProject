# TripWise Frontend — Báo Cáo Kiểm Thử Smoke Test & Nghiệm Thu Tuần 3

- **Phạm vi Tuần 3:** Bản đồ tương tác **Leaflet + OpenStreetMap/CartoDB** (`map.html`), **Gom nhóm QR Offline + Deep Link** (`group.service.js`, `group-invite.js`), **GPS Check-in Geofencing `<= 300m`** (`checkin.js`), **Smart Notice & Resolve Conflict** (`notifications.service.js`, `notice.js`), **Sửa lịch trình thủ công** (`edit_plan.html`) và **Khám phá văn hóa** (`suggestion.html`), cùng 3 module Native (`platform.js`, `geolocation.js`, `share.js`).
- **Môi trường kiểm thử tự động:** `vite preview` (bản build `dist/` mới nhất) + Headless Chrome CDP tại **2 mobile viewport (`360×800` & `393×852`)** + Fault-Injection server cho HTTP `429 Rate Limit`.
- **Kịch bản tự động:** `tests/test_e2e_week3_full.mjs` (kèm các suite đơn lẻ `test_week3_foundation.mjs`, `test_map_week3.mjs`, `test_group_invite_week3.mjs`, `test_checkin_week3.mjs`, `test_notice_week3.mjs`).
- **Ngày chạy nghiệm thu:** `2026-12-04`
- **Tổng quan lỗi tự động:** **0 HTTP 404** | **0 JS Console Exceptions** | **0 Horizontal Overflow** trên toàn bộ màn hình Tuần 3 ở cả `360×800` và `393×852`.

---

## 1. Bảng Kiểm Thử E2E Tuần 3 (`W3-E2E-01 → W3-E2E-06`)

| ID | Luồng / Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái (PASS/FAIL/PENDING) | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **W3-E2E-01** | Bản đồ tương tác & Marker (`map.html`) | Mở `map.html`, kiểm tra chiều cao bản đồ Leaflet, marker đánh số (`L.divIcon`), Polyline lộ trình, bấm lọc ngày (`Tất cả`, `Ngày 1`, `Ngày 2`), chuyển lớp bản đồ, chạm marker & bấm Định vị GPS. | Bản đồ hiển thị full-height (`> 0px`), marker đánh số & polyline rõ nét, lọc ngày cập nhật đúng, chấm GPS xanh pulsing hiển thị, Bottom Card cập nhật ảnh/tên/giờ/chi phí/khoảng cách; không tràn ngang ở `360×800` & `393×852`. | **PASS** | Quan sát: `mapHeight: 514px`, `allMarkers: 8`, `polylines: 4`, `hasUserDot: true`, `ok360: true`, `ok393: true`. |
| **W3-E2E-02** | Gom nhóm (QR Offline, Copy/Share, Join Deep Link) | Bấm **"+ Mời"** trên `itinerary.html` → kiểm tra QR cục bộ (`data:image/png;base64,...`) & mã `TW-DL88` → bấm **Sao chép Link** → mở `home.html?join_code=TW-DL88` bằng user mới và xác nhận tham gia. | Modal hiển thị QR offline rõ nét, Copy đổi nhãn *"Đã sao chép!"*, Deep Link tự mở tab Tham gia nhóm điền sẵn `TW-DL88`, xác nhận tăng thành viên từ `3 → 4`; không tràn ngang. | **PASS** | Quan sát: `code: TW-DL88`, `qrOffline: true`, `copyLbl: "Đã sao chép!"`, `groupMembersAfterJoin: 4`, `ok360/ok393: true`. |
| **W3-E2E-03** | GPS Check-in & Geofencing (`<= 300m`) | Dùng Mock GPS đặt vị trí xa (`> 1.000m`) → bấm **Check-in GPS**; sau đó đặt gần (`<= 50m`) → bấm **Check-in GPS** → reload `itinerary.html`. | Ngoài `300m` bị chặn kèm khoảng cách (`1.586m`); trong `<= 300m` đổi thành **"Đã Check-in ✓"** và tăng tiến độ (`3/4 → 4/4`); sau reload giữ nguyên khóa chống check-in trùng. | **PASS** | Quan sát: `farToast` báo `1.586m`, sau reload `btnText: "Đã Check-in ✓"`, `disabled: true`, `progress: "4/4 thành viên đã đến"`, `ok360/ok393: true`. |
| **W3-E2E-04** | Smart Notice & Resolve Conflict | Mở chuông thông báo trên Header `itinerary.html`, bấm thẻ chưa đọc (`ntf_traffic_02`), sau đó bấm **"Chấp nhận đổi điểm đến"** trên cảnh báo mưa (`ntf_weather_01`). | Thẻ chưa đọc đổi màu ngay sang **Đã đọc** và giảm badge; bấm đổi điểm đến tự động thay điểm ngoài trời bằng điểm trong nhà trực tiếp trên `itinerary.html` và đồng bộ `map.html`. | **PASS** | Quan sát: `trafficRead: true`, điểm thứ 3 Ngày 1 cập nhật ngay thành `Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu`, `ok360/ok393: true`. |
| **W3-E2E-05** | Manual Edit (`edit_plan.html`) & Cultural Explore (`suggestion.html`) | Trên `edit_plan.html`: bấm ▲ đảo điểm #2 lên #1, xóa điểm #3 → bấm **"+ Thêm / Thay thế từ Explore"** → lọc `Cà phê chill` trên `suggestion.html` → bấm **"Thêm vào lịch trình"** (`Tiệm Cà Phê Túi Mơ To`) → bấm **"Lưu thay đổi"**. | Danh sách cập nhật đúng thứ tự mới + địa điểm vừa thêm, điều hướng về `itinerary.html` hiển thị ngay lịch trình mới; nút CTA trên `360×800` không bị `BottomBar` che. | **PASS** | Quan sát: `btnBottom: 630 <= navTop: 734` (`notCovered: true`), `finalItinStops: ["Lẩu gà lá é Tao Ngộ", "Dinh III Bảo Đại", "Tiệm Cà Phê Túi Mơ To"]`, `ok360/ok393: true`. |
| **W3-E2E-06** | Trường hợp biên & HTTP `429 Rate Limit` | Chuyển Real API mode sang Fault-Injection server trả về HTTP `429` (`{"detail": "Bạn thao tác quá nhanh, vui lòng thử lại sau 30 giây."}`) khi bấm **Lưu thay đổi** trên `edit_plan.html`. | Hiển thị thông báo chờ thân thiện, mở khóa lại nút bấm, giữ nguyên dữ liệu đang chỉnh sửa, không crash JS hay tràn khung. | **PASS** | Quan sát: `bannerText` hiển thị đúng `30 giây`, `btnReenabled: true`, `stayedOnEdit: true`, `ok360/ok393: true`. |

---

## 2. Build Vite & Đồng Bộ Capacitor Android

| ID | Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **W3-BUILD-01** | Production Build (`npm run build`) | Chạy `npm.cmd run build` tại `frontend/`. | Exit code `0`, đóng gói sạch `leaflet`, `qrcode` và toàn bộ module Tuần 3 vào `dist/`. | **PASS** | `✓ 82 modules transformed`, `✓ built in 464ms`. |
| **W3-CAP-01** | Capacitor Sync (`npx cap sync android`) | Chạy `npx.cmd cap sync android`. | Exit code `0`, đồng bộ đủ web assets `dist/` sang `android/app/src/main/assets/public/`. | **PASS** | `Sync finished in 0.291s`. |

---

## 3. Hạng Mục Cần Kiểm Thử Trên Android Emulator / Thiết Bị Thật

| ID | Hạng mục | Thao tác kiểm tra | Kết quả mong đợi | Trạng thái | Ghi chú |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **W3-AND-01** | GPS phần cứng Android (`geolocation.js`) | Chạy APK trên thiết bị Android thật, cấp quyền vị trí, bấm Định vị trên `map.html` và Check-in trên `itinerary.html`. | Nhận đúng tọa độ GPS thật, tính đúng khoảng cách Haversine. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Cần thiết bị Android vật lý/Emulator. |
| **W3-AND-02** | Native Share Sheet & Mở Google Maps (`share.js`) | Bấm **Chia sẻ ngay** trong Modal Mời nhóm và bấm **Chỉ đường** trên `map.html`. | Mở đúng hộp thoại chia sẻ hệ thống Android và app Google Maps. | **PENDING (Cần test trên Android Emulator/Thiết bị thật)** | Cần thiết bị Android vật lý/Emulator. |
| **W3-AND-03** | Nối API Tuần 3 thật với FastAPI Backend | Khi nhánh `backend` hoàn thiện `trip_routes.py` & `culture_routes.py`, tắt Mock Mode (`VITE_USE_MOCK_API=false`) và test end-to-end qua LAN. | Toàn bộ 8 endpoint Tuần 3 kết nối khớp schema Contract. | **PENDING (Cần test khi Backend hoàn thiện routes Tuần 3)** | `trip_routes.py` & `culture_routes.py` hiện đang là file khung chờ PR Backend. |
