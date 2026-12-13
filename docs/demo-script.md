# Kịch Bản Trình Diễn Bảo Vệ Đồ Án (Demo Script 5–7 Phút) — TripWise

Tài liệu hướng dẫn từng bước trình diễn ứng dụng **TripWise** trực tiếp trước hội đồng bảo vệ trên điện thoại Android (file `app-debug.apk`) hoặc trình duyệt Mobile Preview (`393×852`), kèm phương án dự phòng Offline/Mock đảm bảo **0 rủi ro trắng trang**.

---

## 1. Chuẩn Bị Trước Giờ Bảo Vệ (3 Phút)

### A. Thông tin tài khoản & dữ liệu mẫu
- **Tài khoản demo mặc định:**
  - Email: `linh.nguyen@tripwise.vn`
  - Mật khẩu: `TripWise@2026`
  - Vai trò: Trưởng nhóm (`OWNER`) chuyến đi mẫu **"Trốn phố về rừng Đà Lạt"** (`Đà Lạt, Lâm Đồng`, 3 ngày 2 đêm, 3 thành viên: *Linh Nguyễn, Minh Quân, Thảo Vy*, ngân sách `6.000.000 ₫`).
- **Mã mời nhóm mẫu:** `TW-DL88`

### B. Chọn chế độ chạy (Real FastAPI vs Mock Mode Dự Phòng)
1. **Phương án chính (Có Wi-Fi ổn định + bật sẵn FastAPI Backend):**
   - Khởi chạy Backend: `uvicorn main:app --host 0.0.0.0 --port 8000` (kiểm tra `ALLOWED_ORIGINS` đã có `http://localhost:5173,http://localhost:4173,http://localhost,https://localhost,capacitor://localhost`).
   - Đặt `VITE_USE_MOCK_API=false` và `VITE_API_BASE_URL=http://<IP-LAN-MAY-TINH>:8000` trong `frontend/.env.local` rồi chạy `npm run android:build`, hoặc chuyển nóng trên Chrome DevTools/WebView Inspector:
     ```js
     localStorage.setItem('tripwise_use_mock_api', 'false');
     localStorage.setItem('tripwise_api_base_url', 'http://<IP-LAN>:8000');
     location.reload();
     ```
2. **Phương án dự phòng tức thì (Mất Wi-Fi / Hội trường mạng yếu / Demo APK độc lập):**
   - Mặc định bản APK `app-debug.apk` bật sẵn **Mock Mode** (`VITE_USE_MOCK_API=true`). Toàn bộ luồng từ Đăng nhập → AI Lập kế hoạch → Bản đồ Leaflet → QR Gom nhóm → GPS Check-in → Smart Notice → Ngân sách & Chia tiền → Xuất PDF đều hoạt động **100% không cần server**.
   - Nếu đang ở Real API mà mạng bất ngờ rớt: chỉ cần chạy `localStorage.setItem('tripwise_use_mock_api', 'true'); location.reload();` (hoặc gỡ/cài lại APK mặc định) — đồng thời thanh thông báo ngoại tuyến sẽ xuất hiện êm thay vì trắng trang.

---

## 2. Kịch Bản Trình Diễn Trực Tiếp (6 Phút)

### Phút 0:00 – 0:45 | Mở đầu, Auth & Pháp lý
1. Mở ứng dụng **TripWise** → màn hình chào `intro.html` phong cách văn hóa Việt & glassmorphism.
2. Bấm **Đăng ký** (`register.html`) → chạm nhanh vào **Điều khoản sử dụng** (`terms.html`) & **Chính sách bảo mật** (`privacy.html`) để cho hội đồng thấy mục lục cuộn mượt & giao diện đồng bộ khung mobile.
3. Quay lại **Đăng nhập** (`login.html`) với `linh.nguyen@tripwise.vn` / `TripWise@2026` → vào **Trang chủ** (`home.html`) hiển thị lời chào cá nhân hóa và chuyến đi đang hoạt động.

### Phút 0:45 – 2:00 | Lập Kế Hoạch AI & Vòng Lặp Phản Hồi (`Generate → Re-plan → Apply`)
1. Từ `home.html`, bấm **Tạo kế hoạch mới** (`plan.html`).
2. *(Điểm cộng Validation)* Nhập thử ngân sách quá thấp `50.000 ₫` → chỉ cho hội đồng thấy hệ thống chặn và cảnh báo ngay (`Tối thiểu 200.000 VNĐ`).
3. Sửa ngân sách thành `3.000.000 ₫/người`, điểm đến **Đà Lạt, Lâm Đồng**, chọn phong cách *Cà phê chill*, *Văn hóa* → bấm **Tạo lịch trình AI**.
4. Trên màn hình **Đề xuất (`proposal.html`)**: giới thiệu nhanh **% Hợp gu**, **Phân bổ ngân sách 6 mục**, **Cảnh báo thời tiết/khả thi**, và **Checklist tự động**.
5. Bấm **Tạo kế hoạch khác** → chọn 1–2 lý do chê (VD: *Quá đông đúc*) → bấm gửi để AI sinh **Bản 2** (`revision: 2`).
6. Bấm **Áp dụng lịch trình** → chuyển sang màn hình **Lịch trình chính thức (`itinerary.html`)**.

### Phút 2:00 – 3:30 | Gom Nhóm QR, GPS Check-in (`<= 300m`) & Smart Notice
1. Trên `itinerary.html`, bấm **+ Mời** → trình diễn **mã QR offline** + mã mời ngắn `TW-DL88` + nút **Sao chép Link / Chia sẻ**.
2. Thử tính năng **GPS Check-in (`<= 300m`)** bằng thanh giả lập QA (hoặc GPS thật):
   - Chọn **Ở xa (> 1.000m)** → bấm **Check-in GPS** tại *Dinh III Bảo Đại* → hệ thống chặn và báo chính xác khoảng cách (`~1.586m > 300m`).
   - Chọn **Gần điểm đến (<= 50m)** → bấm **Check-in GPS** → thành công (**Đã Check-in ✓**), cập nhật tiến độ thành viên và tự khóa chống check-in trùng.
3. Mở biểu tượng **Chuông Thông Báo (Smart Notice)**:
   - Chạm thông báo kẹt xe đèo Prenn để thấy hiệu ứng chuyển trạng thái **Đã đọc / Chưa đọc**.
   - Bấm **"Chấp nhận đổi điểm đến"** trên cảnh báo mưa buổi chiều → lịch trình ngay lập tức thay điểm ngoài trời bằng điểm trong nhà (*Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu*).
4. Chuyển nhanh sang tab **Bản đồ (`map.html`)** → trình diễn bản đồ **Leaflet** với marker đánh số, đường nối lộ trình, lọc theo ngày và nút định vị GPS.

### Phút 3:30 – 4:45 | Sửa Thủ Công, Khám Phá Văn Hóa & Xuất PDF Tiếng Việt
1. Từ `itinerary.html`, bấm nút **cây bút (Chỉnh sửa)** (`edit_plan.html`) → đảo thứ tự hoạt động `▲`/`▼`, bấm **+ Thêm từ Explore** (`suggestion.html`), lọc danh mục **Cà phê chill** → thêm *Tiệm Cà Phê Túi Mơ To* → bấm **Lưu thay đổi** quay lại `itinerary.html`.
2. Ngay trên tiêu đề `itinerary.html`, bấm nút **"Xuất PDF"** → hệ thống hiện trạng thái *"Đang khởi tạo file PDF lịch trình..."* và tải về/chia sẻ tệp **`TripWise_Tron_pho_ve_rung_Da_Lat.pdf`** (3 trang A4, hiển thị đầy đủ thành viên nhóm, timeline + ghi chú văn hóa, ngân sách 6 nhóm chi, checklist với font **tiếng Việt có dấu chuẩn 100%**).

### Phút 4:45 – 6:00 | Ngân Sách 6 Nhóm, Chia Tiền Lẻ Tối Giản Công Nợ & Hồ Sơ
1. Chuyển sang tab **Chi phí (`budget.html`)** → trình diễn **biểu đồ Donut SVG động** & **6 nhóm chi** (Lưu trú, Di chuyển, Ăn uống, Vé tham quan, Mua sắm/Cà phê, Dự phòng).
2. Bấm **Tính tổng chi tiêu (`spending.html`)**:
   - Nhập khoản chi thực tế **`100.000 ₫`** (VD: *Cà phê Túi Mơ To*) chia cho **3 thành viên** → chỉ rõ thuật toán **chia tiền lẻ chuẩn xác** (`33.334 + 33.333 + 33.333 = 100.000 ₫`, không lệch `1 ₫`).
   - Bấm **"Đánh dấu đã trả"** trên bảng **Ai trả cho ai (Tối giản công nợ)** → quay lại `budget.html` chỉ cho hội đồng thấy **Thực chi nhóm** đã đồng bộ tức thì (`1.150.000 ₫`).
3. Mở tab **Cá nhân (`profile.html`)** → trình diễn sửa hồ sơ / gu du lịch, mở **Lịch sử chuyến đi** (nhấn 1 chuyến đi cũ để nạp lại) và giới thiệu nhanh trang **Xóa tài khoản (`delete_account.html`)** có lớp khóa an toàn yêu cầu gõ chữ **`XÓA`**.

---

## 3. Câu Hỏi Hội Đồng Hay Gặp & Gợi Ý Trả Lời Nhanh
- **Tại sao không dùng Google Maps API trả phí cho bản đồ hiển thị?**
  - Frontend sử dụng **Leaflet + OpenStreetMap / Esri** miễn phí, nhẹ và ổn định cho cả Web lẫn Capacitor Android WebView, kết hợp mở chỉ đường rẽ từng chặng trực tiếp bằng Google Maps app (`openExternalMapDirections`).
- **Nếu đang đi du lịch vùng núi (Đà Lạt, Sa Pa) mất 4G thì ứng dụng có bị trắng trang không?**
  - Không: toàn bộ lịch trình `ACTIVE`, ngân sách, chi tiêu nhóm, checklist, QR mời nhóm và bộ tạo PDF tiếng Việt (`pdfmake` + Roboto Unicode VFS) đều chạy được offline hoàn toàn; khi rớt mạng ứng dụng hiện banner *"Bạn đang ngoại tuyến — đang dùng dữ liệu đã lưu"*.
- **Thuật toán chia tiền nhóm xử lý số tiền không chia hết như thế nào?**
  - Dùng phép chia nguyên VNĐ kèm phân bổ phần dư `1 ₫` theo thứ tự xác định (`splitEqualExactVnd`) kết hợp thuật toán tham lam cân bằng số dư ròng (`calculateMinimalSettlements`) giúp tổng nợ luôn bằng chính xác `100%` hóa đơn và tối thiểu số giao dịch chuyển khoản.
