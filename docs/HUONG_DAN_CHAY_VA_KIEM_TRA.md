# Hướng dẫn Chạy & Kiểm tra Dự án TripWise (Windows + VS Code)

Tài liệu ngắn gọn dành cho thành viên nhóm khi chạy và kiểm thử **TripWise** trên máy Windows bằng **PowerShell** trong VS Code.

> **Bảo mật:** Không commit file `.env`, API key, mật khẩu SMTP, App Password hay JWT secret lên GitHub.

---

## 1. Clone dự án & cập nhật `main`

```powershell
git clone https://github.com/Quaandang183/Group02_ComputationalThinkingProject.git
cd Group02_ComputationalThinkingProject
git checkout main
git pull origin main
```

---

## 2. Cài đặt môi trường Python (chỉ dùng 1 `.venv` ở thư mục gốc)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

> Nếu máy chỉ có Python 3.13, thay `py -3.12` bằng `py -3.13`. Không tạo thêm `backend\.venv` riêng để tránh lệch thư viện.

## 3. Cài đặt Frontend

```powershell
cd frontend
npm install
cd ..
```

---

## 4. Cấu hình biến môi trường

### Backend (`backend\.env`)
Sao chép từ mẫu:
```powershell
Copy-Item backend\.env.example backend\.env
```
Các khóa cần chú ý trong `backend\.env`:
- **Database local SQLite (khuyến nghị khi test cá nhân):**
  ```env
  APP_ENV=development
  DEBUG=true
  DATABASE_URL=sqlite:///./tripwise_dalat.db
  ```
- **Gemini API key cá nhân** (tạo tại Google AI Studio — bắt buộc nếu muốn gọi AI thật):
  ```env
  GEMINI_API_KEY=your_personal_gemini_key
  GEMINI_MODEL=gemini-3.5-flash-lite
  ```
- **Tùy chọn (không bắt buộc để chạy local):**
  - `TOMTOM_API_KEY=` (định tuyến / giao thông)
  - `OPENWEATHER_API_KEY=` (dự báo thời tiết)
- **Giữ Google OAuth tắt khi chưa cấu hình Supabase Provider:**
  ```env
  GOOGLE_OAUTH_ENABLED=false
  ```

### Khôi phục mật khẩu qua email (SMTP)
Chức năng **Quên mật khẩu (OTP qua email)** yêu cầu cấu hình SMTP thật trong `backend\.env`:
```env
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your_sender@gmail.com
SMTP_PASSWORD=your_app_password
SMTP_FROM_EMAIL=your_sender@gmail.com
SMTP_USE_TLS=true
```
- Với Gmail, hãy bật 2FA và tạo **App Password** (không dùng mật khẩu Gmail gốc).
- Nếu để trống SMTP, API `/api/v1/auth/forgot-password` sẽ trung thực trả về **HTTP 503** (*chưa cấu hình dịch vụ gửi email*) thay vì giả lập gửi thành công.

### Frontend (`frontend\.env`)
Sao chép từ mẫu:
```powershell
Copy-Item frontend\.env.example frontend\.env
```
Mặc định file mẫu chạy **Real API Mode**:
```env
VITE_API_BASE_URL=http://127.0.0.1:8000
VITE_USE_MOCK_API=false
```

> **Tuyệt đối không** đặt `GEMINI_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `JWT_SECRET_KEY`, `SMTP_PASSWORD` hay `DATABASE_URL` vào biến `VITE_*`.

---

## 5. Seed dữ liệu địa điểm Đà Lạt vào SQLite local

```powershell
cd backend
..\.venv\Scripts\python.exe app\database\seed.py
cd ..
```

---

## 6. Khởi chạy Backend & Frontend (2 terminal PowerShell)

**Terminal 1 — Backend:**
```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

**Terminal 2 — Frontend:**
```powershell
cd frontend
npm run dev
```

---

## 7. Checklist kiểm tra nhanh

1. **Health check:** mở `http://127.0.0.1:8000/health` → mong đợi `{"status":"healthy","database_connected":true}`.
2. **Đăng ký & Đăng nhập:** vào `register.html` → tạo tài khoản → đăng nhập ở `login.html` (kiểm tra request đi tới `http://127.0.0.1:8000/api/v1/auth/...`).
3. **Tạo lịch trình:** vào `plan.html` → nhập Đà Lạt, ngày đi, ngân sách hợp lý → tạo lịch trình → `proposal.html` → áp dụng sang `itinerary.html`.
4. **Đổi mật khẩu:** vào `profile.html` → **Hồ sơ cá nhân** → **Đổi mật khẩu**:
   - Nhập sai mật khẩu hiện tại → báo lỗi `403` (không tự đăng xuất).
   - Nhập mật khẩu mới hợp lệ → cập nhật thành công; token cũ trên thiết bị/tab khác bị thu hồi (`401`).
   - Đăng nhập lại bằng mật khẩu cũ thất bại (`401`), bằng mật khẩu mới thành công (`200`).
5. **Quên mật khẩu:** chỉ gửi OTP thật khi đã điền SMTP trong `backend\.env`. Khi chưa cấu hình SMTP, giao diện hiển thị thông báo dịch vụ email chưa sẵn sàng (`503`).

---

## 8. Mock API vs Real API

- **Real API Mode (`VITE_USE_MOCK_API=false`):** Mặc định khi tích hợp & kiểm thử. Gọi trực tiếp FastAPI Backend, không tự chuyển về Mock khi Backend lỗi.
- **Mock API Mode (`VITE_USE_MOCK_API=true`):** Chỉ dùng khi muốn xem UI độc lập mà không bật Backend. Khi `VITE_USE_MOCK_API=false`, `localStorage` cũ (`tripwise_use_mock_api=true`) sẽ **không** ghi đè sang Mock.

---

## 9. Đính chính giả định khi viết script kiểm thử

| Hạng mục | Giả định sai thường gặp | Đúng theo contract hiện tại |
|---|---|---|
| Khám phá địa điểm | `GET /api/v1/places/explore` | **`GET /api/v1/culture/explore`** |
| Check-in GPS | Check-in cho chuyến đi ngày tương lai | Phải **đúng ngày tham quan** (`start_date + day_number - 1 == hôm nay`, nếu khác trả `409`) |
| Thêm khoản chi | Gửi `description`, `paid_by_user_id`, `split_among_user_ids` | Theo `ExpenseRequest`: **`title`**, **`amount`**, **`payer_id`**, **`participant_ids`**, `category`, `split_type` |

---

## 10. Lỗi khởi động thường gặp

- **`ModuleNotFoundError: No module named 'fastapi'`:** Bạn đang chạy nhầm Python global hoặc `backend\.venv`. Hãy dùng `.\.venv\Scripts\python.exe` ở thư mục gốc.
- **Cảnh báo `bcrypt.__about__` từ `passlib`:** Cài lại đúng phiên bản đã ghim `.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt` (`bcrypt==4.0.1`).
- **Frontend không gọi được Backend (CORS / network error):** Kiểm tra Backend đang chạy tại `http://127.0.0.1:8000` và `VITE_API_BASE_URL` trong `frontend\.env` không có dấu `/api/v1` ở cuối.
- **Lỗi `503` khi bấm Quên mật khẩu:** Chưa cấu hình `SMTP_HOST`, `SMTP_FROM_EMAIL` (hoặc thiếu `SMTP_USERNAME`/`SMTP_PASSWORD`) trong `backend\.env`.
