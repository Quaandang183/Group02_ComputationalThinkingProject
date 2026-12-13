# TripWise Frontend — Tổng Hợp Test Cases Kiểm Thử (Tuần 1 → Tuần 4)

- **Dự án:** TripWise — Trợ lý Du lịch Cá nhân hóa & Khám phá Văn hóa (Vite 8 MPA + Capacitor 8 Android)
- **Phạm vi:** 16/16 màn hình (`auth/`, `trip/`, `finance/`, `account/`), chế độ Mock độc lập & tương thích FastAPI `/api/v1`
- **Môi trường kiểm thử tự động:** `npm run build` → `vite preview` (`dist/`) trên Chromium/Chrome DevTools Protocol ở 3 viewport di động **`360×800`**, **`393×852`**, **`412×915`**
- **Ngày tổng duyệt:** 2026-12-13

---

## 1. Bảng Tóm Tắt Kết Quả Theo Tuần

| Giai đoạn | Script kiểm thử tự động | Tổng số nhóm test | Đạt (`PASS`) | Chờ máy thật (`PENDING`) | Lỗi 404 / JS Console |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Tuần 1 — Nền tảng, Asset & Liên kết** | `frontend/tests/week1/verify_images_paths.py`, `check_links.py` | 4 | 4 | 0 | `0 / 0` |
| **Tuần 2 — Auth & Core AI Planning** | `frontend/tests/week2/test_e2e_week2_full.mjs` | 6 | 6 | 0 | `0 / 0` |
| **Tuần 3 — Map, Group QR, GPS, Notice & Edit/Explore** | `frontend/tests/week3/test_legal_pages.mjs`, `test_e2e_week3_full.mjs` | 7 | 7 | 0 | `0 / 0` |
| **Tuần 4 — UI States, Budget, Expenses, Account, Export PDF & 16-Screen Audit** | `frontend/tests/week4/test_e2e_week4_full.mjs` | 12 | 12 | 0 | `0 / 0` |
| **Android Native Hardware (Thực địa)** | Kiểm thử thủ công trên thiết bị Android thật (`app-debug.apk`) | 3 | — | 3 | — |

---

## 2. Danh Sách Chi Tiết Test Cases (Tuần 1 → Tuần 4)

### A. Tuần 1 — Kiến Trúc, Tài Nguyên & Điều Hướng
| Mã TC | Mức độ | Màn hình / Module | Mô tả kịch bản kiểm thử | Kết quả kỳ vọng | Trạng thái |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `TC-W1-01` | `P0` | `index.html` → `intro.html` | Truy cập gốc `/` hoặc `index.html` | Tự động chuyển hướng mượt sang `src/screens/auth/intro.html` | **PASS** |
| `TC-W1-02` | `P0` | 16 màn hình HTML + CSS + JS | Chạy `verify_images_paths.py` kiểm tra 100% ảnh cục bộ | `broken=0` trên toàn bộ 16 màn hình, `mock-data.js` và CSS | **PASS** |
| `TC-W1-03` | `P0` | 16 màn hình HTML | Chạy `check_links.py` rà soát liên kết nội bộ & `#` | `Broken local links: 0`, `Dead hash links (#): 0` | **PASS** |
| `TC-W1-04` | `P1` | `vite.config.js` + `dist/` | Chạy `npm run build` | Build hoàn tất `exit code = 0`, đủ 16 màn hình trong `dist/src/screens/` | **PASS** |

### B. Tuần 2 — Auth, Pháp Lý & Core AI Planning
| Mã TC | Mức độ | Màn hình / Module | Mô tả kịch bản kiểm thử | Kết quả kỳ vọng | Trạng thái |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `TC-W2-01` | `P0` | `register.html`, `terms.html`, `privacy.html` | Kiểm tra 2 liên kết *"Điều khoản sử dụng"* & *"Chính sách bảo mật"* và mở 2 trang pháp lý | In đậm (`>= 600`), không gạch chân, không đổi màu tím; 2 trang hiển thị khung Mobile đồng bộ | **PASS** |
| `TC-W2-02` | `P0` | `login.html` → `home.html` | Đăng nhập với tài khoản mẫu `linh.nguyen@tripwise.vn` / `TripWise@2026` | Lưu JWT token + `tripwise_user`, chuyển hướng `home.html` và đồng bộ tên `"Linh Nguyễn"` | **PASS** |
| `TC-W2-03` | `P0` | `plan.html` (Case biên) | Nhập ngân sách quá thấp (`50.000 ₫ < 200.000 ₫`), để trống điểm đến, ngày kết thúc < ngày bắt đầu | Chặn submit, hiển thị thông báo tiếng Việt rõ ràng (`#errPlanBudget` chứa `200.000`), không gọi API | **PASS** |
| `TC-W2-04` | `P0` | `plan.html` → `proposal.html` | Nhập lịch trình Đà Lạt hợp lệ (`3.000.000 ₫`) → bấm tạo kế hoạch AI | Hiện loading overlay → chuyển `proposal.html` hiển thị `% Hợp gu`, 6 mục ngân sách, cảnh báo, checklist | **PASS** |
| `TC-W2-05` | `P0` | `proposal.html` | Bấm **Tạo kế hoạch khác**, chọn lý do chê & gửi phản hồi (`POST /replan-feedback`) | Sinh bản nháp `Bản 2` (`revision >= 2`), cập nhật timeline & thông báo phản hồi | **PASS** |
| `TC-W2-06` | `P0` | `proposal.html` → `itinerary.html` | Bấm **Áp dụng lịch trình** (`POST /apply`) | Chuyển trạng thái `ACTIVE`, điều hướng `itinerary.html` và đồng bộ thẻ chuyến đi lên `home.html` | **PASS** |
| `TC-W2-07` | `P1` | `api-client.js` (Case biên lỗi) | Mô phỏng HTTP `401`, `429`, `408 Timeout`, `Network Error` | `401` xóa session về `login.html`; `429` mở khóa nút & báo chờ; không crash JS | **PASS** |

### C. Tuần 3 — Bản Đồ Leaflet, Gom Nhóm QR, GPS Check-in, Smart Notice & Sửa Thủ Công
| Mã TC | Mức độ | Màn hình / Module | Mô tả kịch bản kiểm thử | Kết quả kỳ vọng | Trạng thái |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `TC-W3-01` | `P0` | `map.html` | Mở bản đồ lộ trình Leaflet, lọc ngày `Tất cả`, bật định vị GPS | Render marker đánh số `.tw-map-marker`, đường nối Polyline, chấm GPS `.tw-user-dot`, 0 tràn ngang | **PASS** |
| `TC-W3-02` | `P0` | `itinerary.html`, `home.html` | Mở modal **"+ Mời"**, kiểm tra QR offline, Copy link & tham gia qua `?join_code=TW-DL88` | QR `data:image/png;base64,...`, mã `TW-DL88`, Copy đổi *"Đã sao chép!"*, Join tăng nhóm lên `4` thành viên | **PASS** |
| `TC-W3-03` | `P0` | `itinerary.html` (GPS `> 300m` & `<= 300m`) | Check-in khi cách `> 300m` (`1.586m`), sau đó Check-in khi `<= 300m`, tải lại trang | Ngoài `300m` bị chặn + cảnh báo khoảng cách; trong `300m` thành công (`Đã Check-in ✓`), tăng tiến độ & giữ khóa sau reload | **PASS** |
| `TC-W3-04` | `P0` | `notice.js` (Smart Notice) | Bấm thông báo giao thông (`PATCH /read`) và bấm **"Chấp nhận đổi điểm đến"** cảnh báo mưa (`POST /resolve-conflict`) | Đổi màu Đã đọc/Chưa đọc rõ ràng; điểm ngoài trời tự động đổi sang `"Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu"` trên `itinerary.html` | **PASS** |
| `TC-W3-05` | `P1` | `edit_plan.html` & `suggestion.html` | Đổi thứ tự `▲`/`▼`, xóa điểm, bấm thêm từ Explore, lọc `Cà phê chill`, thêm `"Tiệm Cà Phê Túi Mơ To"`, lưu `PUT /manual-edit` | Cập nhật tức thì về `itinerary.html`; nút CTA không bị `BottomBar` che ở `360×800` | **PASS** |
| `TC-W3-06` | `P1` | `edit_plan.html` (HTTP `429`) | Mô phỏng `429 Rate Limit` khi lưu chỉnh sửa | Hiện banner *"Bạn thao tác quá nhanh, vui lòng thử lại sau 30 giây."*, mở khóa lại nút Lưu | **PASS** |

### D. Tuần 4 — UI States, Ngân Sách 6 Nhóm, Chi Tiêu & Chia Tiền Lẻ, Tài Khoản & Xuất PDF
| Mã TC | Mức độ | Màn hình / Module | Mô tả kịch bản kiểm thử | Kết quả kỳ vọng | Trạng thái |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `TC-W4-01` | `P0` | `ui-state.js` (Offline & Keyboard Guard) | Kích hoạt sự kiện mất mạng `offline` rồi có mạng `online` | Hiện thanh thông báo ngoại tuyến `.tw-offline-banner.is-visible` và tự ẩn khi online | **PASS** |
| `TC-W4-02` | `P0` | `ui-state.js` (Empty / Error / Retry / GPS Denied) | Mở trạng thái rỗng, mô phỏng lỗi mạng + bấm **Thử lại**, mô phỏng từ chối quyền GPS | Hiển thị Empty/Error/Retry tiếng Việt gọn đẹp, không trắng trang, không còn `alert()` thô | **PASS** |
| `TC-W4-03` | `P1` | `budget.html` (`finance/budget.js`) | Nạp dự toán ngân sách 6 nhóm chi & biểu đồ SVG Donut động + trường hợp biên ngân sách `0 ₫` | Đủ 6 thẻ danh mục, biểu đồ SVG Donut 7 vòng tròn động, 0 `NaN`/`undefined` kể cả khi ngân sách `0` | **PASS** |
| `TC-W4-04` | `P2` | `spending.html` (`expenses.service.js`) | Nhập khoản chi **`100.000 ₫`** chia đều cho **3 người** (case biên chia tiền lẻ) | Chia chuẩn `33.334 + 33.333 + 33.333 = 100.000 ₫` (lệch `0 đ`), cập nhật tổng `1.150.000 ₫` | **PASS** |
| `TC-W4-05` | `P2` | `spending.html` → `budget.html` | Bấm **"Đánh dấu đã trả"** (`Settle`) trên bảng tối giản công nợ, reload trang & mở lại `budget.html` | Trạng thái `"Đã thanh toán ✓"` bền vững sau reload; thực chi `1.150.000 ₫` đồng bộ ngay lên `budget.html` | **PASS** |
| `TC-W4-06` | `P2` | `profile.html` (`account/profile.js`) | Sửa họ tên, email, bio và chọn thêm tag sở thích du lịch → reload → kiểm tra `home.html` | Lưu bền vững qua reload và đồng bộ ngay tên người dùng mới lên Header `home.html` | **PASS** |
| `TC-W4-07` | `P2` | `profile.html` (Lịch sử chuyến đi) | Mở modal Lịch sử chuyến đi → bấm thẻ `DRAFT` và bấm thẻ lịch sử đã lưu | `DRAFT` mở `proposal.html?trip_id=...`; chuyến `ACTIVE`/`COMPLETED` nạp đúng tiêu đề lên `itinerary.html` | **PASS** |
| `TC-W4-08` | `P2` | `profile.html` → `login.html` | Bấm **Đăng xuất** → xác nhận | Xóa sạch `tripwise_token`, `tripwise_user`, `isLoggedIn` và chuyển về `login.html` | **PASS** |
| `TC-W4-09` | `P2` | `delete_account.html` (`delete-account.js`) | Kiểm tra khóa nút trước khi gõ `"XÓA"` → gõ `"XÓA"` → xác nhận xóa tài khoản | Ban đầu bị khóa (`disabled=true`), mở khóa khi gõ đúng `"XÓA"`, xóa sạch 100% key `tripwise_*` và về `intro.html` | **PASS** |
| `TC-W4-10` | `P2` | `itinerary.html` (`export.js` + `share.js`) | Bấm nút **"Xuất PDF"** (Client Mode & Dual-Mode Backend Priority / Fallback) | Tải xuống tệp `TripWise_Tron_pho_ve_rung_Da_Lat.pdf` (`~62–64 KB`, header `%PDF-1.3`), đủ 3 trang A4, hiển thị chuẩn 100% tiếng Việt có dấu | **PASS** |
| `TC-W4-11` | `P0` | Toàn bộ **16/16 màn hình** | Đo `document.documentElement.scrollWidth <= window.innerWidth` ở `360×800`, `393×852`, `412×915` | **48/48 viewport checks PASS**, `0` HTTP 404, `0` Console JS exceptions | **PASS** |

### E. Kiểm Thử Phần Cứng Android Thực Địa (Cần Thiết Bị Thật / Emulator)
| Mã TC | Mức độ | Màn hình / Module | Mô tả kịch bản kiểm thử | Kết quả kỳ vọng | Trạng thái |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `TC-AND-01` | `P1` | `app-debug.apk` (GPS phần cứng) | Cấp quyền & từ chối quyền định vị GPS vật lý trên điện thoại Android thật | GPS thật hoạt động trên `map.html` & `itinerary.html`; khi từ chối hiện hướng dẫn thân thiện | **PENDING thiết bị thật** |
| `TC-AND-02` | `P1` | `app-debug.apk` (Native Share & PDF) | Bấm **Chia sẻ nhóm** và **Xuất PDF** trên điện thoại Android thật | Mở Native Share Sheet (Zalo / Messenger / Google Drive) hoặc tải tệp PDF mượt mà | **PENDING thiết bị thật** |
| `TC-AND-03` | `P1` | `app-debug.apk` (FastAPI LAN) | Chuyển sang `REAL_API` qua IP LAN Wi-Fi (`http://192.168.x.x:8000`) trên máy thật | Gọi trực tiếp FastAPI backend thật mượt mà không lỗi cleartext/CORS | **PENDING thiết bị thật** |
