# TripWise Frontend — Nhật Ký Lỗi & Khắc Phục (Bug Log Tuần 1 → Tuần 4)

Tài liệu ghi nhận toàn bộ lỗi thực tế đã phát hiện trong quá trình kiểm thử UI/UX, E2E tự động và kiểm thử hồi quy liên tuần, kèm nguyên nhân gốc và giải pháp đã xử lý triệt để.

---

## 1. Bảng Tổng Hợp Bug Đã Phát Hiện & Sửa Xong (`FIXED`)

| Mã Bug | Mức độ | Giai đoạn | Màn hình / File liên quan | Mô tả lỗi phát hiện | Nguyên nhân & Cách khắc phục | Trạng thái |
| :--- | :---: | :---: | :--- | :--- | :--- | :---: |
| `BUG-01` | `P1` | Tuần 3 | `register.html`, `auth.css` | 2 liên kết *"Điều khoản sử dụng"* và *"Chính sách bảo mật"* bị dính style mặc định trình duyệt (màu tím `a:visited`, gạch chân dày, chữ mảnh). | Ghi đè rõ selector `.terms-checkbox-label a:link/:visited/:hover` với `font-weight: 700`, màu đồng nhất dòng chữ, `text-decoration: none`. | **FIXED** |
| `BUG-02` | `P1` | Tuần 3 | `terms.html`, `privacy.html`, `legal.css` | 2 trang pháp lý trải rộng toàn màn hình máy tính và lệch nền/font so với các trang Auth. | Đưa vào khung `.app-container` Mobile (`393px`), kế thừa nền họa tiết + glassmorphism và mục lục cuộn mượt đồng bộ `register.html`. | **FIXED** |
| `BUG-03` | `P1` | Tuần 3 | `itinerary.html`, `budget.html`, `trips.service.js` | Nút Share thừa kế bên nút chỉnh sửa; tên chuyến đi chưa đồng bộ giữa lịch sử và tiêu đề các trang; thanh `ACTIVE` & `Thành viên` nằm trên tab `Lịch trình / Chi phí`. | Chuẩn hóa bố cục Header & đặt thanh `ACTIVE` + `Thành viên` dưới tab chuyển đổi trên cả `itinerary.html` và `budget.html`; thống nhất Single Source of Truth tên chuyến đi. | **FIXED** |
| `BUG-04` | `P0` | Tuần 4 (`P0`) | `home.html`, `login.html`, `ui-state.js` | Một số nút phụ (tìm kiếm/lọc trên `home.html`, *"Quên mật khẩu?"* trên `login.html`, icon tim trong `#modalLovedPlaces`) là nút chết hoặc còn dùng `alert()` chặn luồng WebView. | Loại bỏ toàn bộ `alert()` thô, thay bằng `showToast()`, hoàn thiện xử lý tìm kiếm/lọc, hướng dẫn khôi phục mật khẩu và tương tác yêu thích đồng bộ. | **FIXED** |
| `BUG-05` | `P1` | Tuần 4 (`P0`) | `itinerary.js`, `suggestion.js`, `budget.css` | Khi `itinerary.html` vào Empty State vẫn còn khung `#itineraryMetaSummary` rỗng; `suggestion.js` hiện trùng banner lỗi khi đã có `renderErrorState`; `.budget-trip-switcher-wrap` sát lề ngang trên `360px`. | Ẩn `#itineraryMetaSummary` trong `renderNoTripEmptyState()`; tránh hiển thị song song banner trùng; thêm `padding: 0 16px` căn đều trên `budget.css`. | **FIXED** |
| `BUG-06` | `P1` | Tuần 4 (`P1`) | `budget.html`, `finance/budget.js` | Số liệu ngân sách và biểu đồ tròn phân bổ trước Tuần 4 còn hard-code tĩnh; chia tỷ lệ khi ngân sách `0 ₫` có nguy cơ sinh `NaN`. | Viết `normalizeBudgetData(trip)` luôn chuẩn hóa đủ 6 nhóm chi, bảo vệ chia cho `0`, vẽ SVG Donut & thanh tiến trình 100% động và đồng bộ thực chi từ `spending.html`. | **FIXED** |
| `BUG-07` | `P1` | Tuần 4 (`P2`) | `account/profile.js`, `profile.html` | Script inline cũ trong `profile.html` trùng lặp logic modal, danh sách chuyến đi tĩnh không đồng bộ với chuyến `DRAFT`/`ACTIVE` đang có. | Chuyển toàn bộ vòng đời sang `src/js/features/account/profile.js`, nối trực tiếp `authService` (`GET/PUT /me`) và `tripsService` (mở đúng `proposal.html` cho `DRAFT`, `itinerary.html` cho `ACTIVE`/`COMPLETED`). | **FIXED** |
| `BUG-08` | `P1` | Tuần 4 (`P2`) | `trips/export.js` | Khi xuất PDF ở Client Mode lần đầu: (1) gọi nhầm `groupService.getGroupMembers` nên PDF chỉ hiện `1 thành viên` thay vì `3 thành viên`; (2) hàng đầu tiên của Ngày 2 bị cắt đôi giữa trang 1 và trang 2. | Đổi sang `groupService.getTripMembers(trip.trip_id)` hiển thị đủ 3 thành viên nhóm và thêm `dontBreakRows: true` cho bảng timeline/ngân sách/checklist. Kiểm tra trực quan 3 trang A4 xác nhận hết lỗi hoàn toàn. | **FIXED** |

---

## 2. Mục Theo Dõi / Backlog (Không Chặn Release)

| Mã mục | Mức độ | Phạm vi | Mô tả & Phương án xử lý |
| :--- | :---: | :--- | :--- |
| `BL-01` | `P2` | `backend/app/api/auth_routes.py` ↔ `auth.service.js` | Backend hiện mới mở `POST /register`, `POST /login`, `GET /me` (chưa có `PUT /me` và `DELETE /me`). Frontend `auth.service.js` đã gọi sẵn `PUT/DELETE /api/v1/auth/me` khi bật `REAL_API` và tự fallback êm khi gặp `404`/`405` để không đứt trải nghiệm. |
| `BL-02` | `P2` | `frontend/dist/assets/` (Chunk Size) | Thư viện `pdfmake` (`848 kB`) và `vfs_fonts` (`854 kB`) là 2 chunk lớn nhưng đã được tách bằng dynamic `import()`, chỉ tải khi người dùng bấm **"Xuất PDF"** nên không ảnh hưởng tốc độ mở trang. |
| `BL-03` | `P1` | Thiết bị Android thật | Các bài test phần cứng GPS thực địa, Native Share Sheet (Zalo/Messenger) và kết nối FastAPI qua Wi-Fi LAN cần chạy bổ sung 1 lượt trên điện thoại thuyết trình trước giờ bảo vệ (theo `docs/demo-script.md`). |
