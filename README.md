```text
tripwise/
├── frontend/                           # Giao diện Mobile-first (HTML5/CSS3/JS ES Modules + Vite 8 MPA + Capacitor 8 Android)
│   ├── src/
│   │   ├── screens/                    # 16 màn hình HTML chia theo 4 cụm (auth, trip, finance, account)
│   │   ├── css/                        # Kiến trúc CSS 3 tầng (base.css, components/, pages/)
│   │   ├── js/                         # Kiến trúc JS 5 lớp (core/, services/, features/, components/, native/)
│   │   └── images/                     # Kho ảnh tập trung (avatars, backgrounds, destinations, icons)
│   ├── android/                        # Dự án Capacitor Android (đã cấu hình INTERNET & cleartext HTTP cho LAN)
│   ├── docs/                           # Tài liệu UI Inventory & API Contract Frontend (api-contract-frontend.md)
│   ├── tests/                          # Bộ kiểm thử E2E tự động & báo cáo Smoke Test (Tuần 1 → Tuần 4)
│   └── README.md                       # Hướng dẫn chi tiết cài đặt, Mock/Real API & build Android
│
├── backend/                            # Hệ thống xử lý ngầm, CSDL & AI (FastAPI)
│   ├── app/
│   │   ├── __init__.py                 # Đánh dấu package chính của ứng dụng
│   │   │
│   │   ├── api/                        # 🔌 CỔNG GIAO TIẾP API (ENDPOINTS)
│   │   │   ├── __init__.py
│   │   │   ├── auth_routes.py          # (Tùy chọn) API Đăng nhập, Đăng ký, lấy thông tin User hiện tại
│   │   │   ├── trip_routes.py          # API Tạo/Áp dụng/Tạo lại lịch trình, Link mời nhóm, Check-in & Chia tiền
│   │   │   └── culture_routes.py       # API Khám phá văn hóa & Quản lý thông báo Notice (Đã đọc/Chưa đọc)
│   │   │
│   │   ├── core/                       # 🛡️ BẢO MẬT & CẤU HÌNH HỆ THỐNG
│   │   │   ├── __init__.py
│   │   │   ├── config.py               # Đọc biến môi trường từ .env (API Keys, DB URL, cấu hình Deep Link)
│   │   │   └── security.py             # Mã hóa Bcrypt, xác thực JWT, phân quyền nhóm & Rate Limiting chống spam AI
│   │   │
│   │   ├── database/                   # 🗄️ CƠ SỞ DỮ LIỆU & TRUY VẤN TỐI ƯU
│   │   │   ├── raw_data/               # Thư mục chứa các file JSON/CSV dữ liệu địa điểm & văn hóa gốc
│   │   │   ├── __init__.py
│   │   │   ├── connection.py           # Khởi tạo kết nối DB, quản lý Session & cấu hình Connection Pooling
│   │   │   ├── models.py               # Định nghĩa bảng ORM + Indexing (Users, Trips, Places, Trip_Members, Checkins, Notifications, Expenses...)
│   │   │   ├── queries.py              # Gom toàn bộ hàm CRUD & truy vấn tối ưu (Lọc điểm, lấy nhóm, cập nhật Notice)
│   │   │   └── seed.py                 # Script đọc dữ liệu từ raw_data/ và nạp tự động vào Database
│   │   │
│   │   ├── modules/                    # 🧠 4 MÔ-ĐUN CỐT LÕI (TRAVELAGENT ARCHITECTURE)
│   │   │   ├── __init__.py
│   │   │   │
│   │   │   ├── memory/                 # [Mô-đun 1: Bộ nhớ]
│   │   │   │   ├── __init__.py
│   │   │   │   ├── short_term.py       # Lưu phiên làm việc, bản nháp, lý do chê khi bấm "Tạo kế hoạch khác" & tiến độ Check-in
│   │   │   │   ├── long_term.py        # Đọc/cập nhật gu du lịch dài hạn & hợp nhất sở thích chung của cả nhóm (Group Profile)
│   │   │   │   └── memory_extractor.py # Dùng LLM phân tích hành vi sửa/xóa điểm & tag phản hồi để rút trích sở thích mới
│   │   │   │
│   │   │   ├── planning/               # [Mô-đun 4: Lập kế hoạch - Lõi trung tâm]
│   │   │   │   ├── __init__.py
│   │   │   │   ├── prompts.py          # Chứa System Prompts ép AI đóng vai TravelAgent & trả về đúng định dạng
│   │   │   │   ├── json_schemas.py     # Định nghĩa Pydantic Models đầu vào/đầu ra cho Lịch trình, Nhóm, Check-in, Ngân sách
│   │   │   │   ├── budget_planner.py   # Phân bổ ngân sách 6 mục + Thuật toán Chia tiền nhóm & Tối giản công nợ (Làm sau)
│   │   │   │   ├── checklist_generator.py # Gọi AI sinh danh sách vật dụng cần chuẩn bị theo thời tiết & địa điểm
│   │   │   │   ├── route_optimizer.py  # Thuật toán TSP/Greedy sắp xếp thứ tự điểm đi tối ưu quãng đường di chuyển
│   │   │   │   ├── feasibility_checker.py # Kiểm tra chéo 3 điều kiện: Giờ mở cửa, Quỹ thời gian (sau Check-in) & Thời tiết/Ngân sách
│   │   │   │   └── replanning_engine.py# Tự động đổi điểm khi mưa/tắc đường (bắn ra Notice) & Tạo lại kế hoạch theo phản hồi chê
│   │   │   │
│   │   │   ├── recommendation/         # [Mô-đun 3: Gợi ý & Khám phá]
│   │   │   │   ├── __init__.py
│   │   │   │   ├── cultural_explorer.py# Truy xuất danh sách địa điểm & bài học văn hóa đặc sắc tại địa phương
│   │   │   │   └── reranker.py         # Chấm điểm độ hợp gu (% Match), xếp hạng địa điểm & sinh bộ tag đoán ý khi người dùng chê
│   │   │   │
│   │   │   └── tool_usage/             # [Mô-đun 2: Sử dụng công cụ bên ngoài]
│   │   │       ├── __init__.py
│   │   │       ├── maps_service.py     # Gọi Maps API lấy khoảng cách, lộ trình, cảnh báo tắc đường & tính khoảng cách GPS Check-in
│   │   │       ├── weather_service.py  # Gọi OpenWeather API lấy dự báo thời tiết & kích hoạt cảnh báo mưa cho trang Notice
│   │   │       ├── places_service.py   # Kết hợp DB nội bộ & Google Places API lấy giờ đóng/mở cửa, giá vé thực tế
│   │   │       └── agent_tools.py      # Định nghĩa Function Calling / Tool Schema để LLM tự động gọi 3 service trên
│   │   │
│   │   └── utils/                      # 🛠️ TIỆN ÍCH PHỤ TRỢ
│   │       ├── __init__.py
│   │       └── exporter.py             # Xuất lịch trình ra file PDF + Sinh mã mời ngắn (invite_code) & QR/Link gom nhóm
│   │
│   ├── tests/                          # 🧪 KIỂM THỬ TỰ ĐỘNG (QA/QC)
│   │   ├── __init__.py
│   │   ├── conftest.py                 # Khởi tạo DB ảo (SQLite in-memory) & Mock dữ liệu AI/Maps để test không tốn quota
│   │   ├── test_feasibility.py         # Test trường hợp biên: Ngân sách thấp, mưa bão, trùng giờ, GPS Check-in & Chia tiền lẻ
│   │   └── test_api_endpoints.py       # Test luồng gọi API: Tạo nhóm qua link, trạng thái Đã đọc/Chưa đọc Notice & Rate Limit
│   │
│   ├── .env.example                    # File mẫu khai báo danh sách các biến môi trường cần thiết
│   ├── requirements.txt                # Danh sách các thư viện Python cần cài đặt (FastAPI, SQLAlchemy, SlowAPI...)
│   └── main.py                         # Điểm khởi chạy Server FastAPI, gắn Middleware CORS, Rate Limiter & nạp Routers
│
└── docs/                               # 📄 TÀI LIỆU & BÁO CÁO ĐỒ ÁN
    ├── frontend-test-cases.md          # Tổng hợp Test Cases kiểm thử Tuần 1 → Tuần 4
    ├── frontend-bug-log.md             # Nhật ký lỗi đã phát hiện & khắc phục
    ├── demo-script.md                  # Kịch bản trình diễn bảo vệ đồ án (5–7 phút)
    └── presentation/                   # Slide thuyết trình, kịch bản bảo vệ & video demo dự phòng
```


# 🤝 Quy Tắc Làm Việc Nhóm & Đóng Góp Code - Dự Án TripWise

Tài liệu này quy định các nguyên tắc thống nhất về Git, phân vùng file và chuẩn viết code cho toàn bộ thành viên dự án **TripWise (Mobile App + AI Backend)** nhằm tránh xung đột (conflict) và đảm bảo tiến độ 4 tuần.

## 1. Quy Tắc Git & Phân Nhánh (Mô Hình 2 Tầng)

### 1.1. Cấu trúc 2 tầng nhánh
* **`main`**: Nhánh chính chứa code chung của cả nhóm.
* **Nhánh cố định theo vai trò (Mỗi người 1 nhánh duy nhất suốt 4 tuần)**:
  * Backend: `backend`
  * Security & DB: `security-db`
  * AI Integration: `ai`
  * Frontend: `frontend`
  * QA/QC: `qa-qc`

### 1.2. Quy trình 3 bước mỗi khi Push code
1. **Kéo code mới nhất từ `main` về nhánh của mình** (để tránh lệch code với các bạn khác):
   ```bash
   git pull origin main
   ```
2. **Lưu và đẩy code lên nhánh của mình**:
   ```bash
   git add .
   git commit -m "Mô tả ngắn gọn việc vừa làm"
   git push origin <tên-nhánh-của-bạn>
   ```
3. **Lên GitHub bấm nút "Create Pull Request"** để gộp nhánh của bạn vào `main` (Không push thẳng trực tiếp vào `main`).

### 1.3. Cách ghi tin nhắn Commit dễ nhìn
Ghi ngắn gọn theo dạng `[Vai trò] Việc vừa làm`:
* `[DB] Tạo 10 bảng trong models.py`
* `[BE] Viết API tạo lịch trình và check-in GPS`
* `[AI] Viết prompt chấm điểm địa điểm`
* `[FE] Hoàn thiện màn hình đề xuất lịch trình`

## 2. Quy Tắc Phân Vùng & Sở Hữu File (Tránh Đụng Độ Code)

Ai phụ trách file nào theo bảng Timeline thì chỉ chỉnh sửa trong file đó. Với **4 file dùng chung (Điểm nóng dễ conflict)**, toàn nhóm tuân thủ quy tắc sau:

1. **`backend/app/modules/planning/json_schemas.py`** *(Backend + AI Integration)*:
   * Chốt cứng tên trường dữ liệu ngay đầu Tuần 1–2.
   * Bất kỳ ai muốn đổi tên biến hoặc thêm trường mới trong file này **phải nhắn báo lên nhóm** để Frontend, Backend và AI cập nhật đồng bộ.
2. **`backend/app/database/queries.py`** *(Backend + Security & DB)*:
   * Chia sẵn file thành 4 khu vực bằng dòng comment lớn, ai viết hàm thuộc mảng nào thì đặt đúng vào khu vực đó (không viết đan xen):
   ```python
   # ==========================================
   # 1. AUTH & SECURITY QUERIES (Security & DB)
   # ==========================================

   # ==========================================
   # 2. PLACES & SEED QUERIES (Security & DB)
   # ==========================================

   # ==========================================
   # 3. TRIP, GROUP & CHECK-IN QUERIES (Backend)
   # ==========================================

   # ==========================================
   # 4. NOTICE & EXPENSE QUERIES (Backend)
   # ==========================================
   ```
3. **`backend/main.py`** *(Chỉ Backend chính chỉnh sửa)*:
   * Dùng để khởi tạo FastAPI, gắn CORS, Rate Limiter và nạp các Router từ `api/`. Các thành viên khác không tự ý sửa file này.
4. **`backend/requirements.txt`**:
   * Ai cài thêm thư viện mới bằng `pip install <tên-thư-viện>` phải ghi ngay tên và phiên bản thư viện đó vào `requirements.txt` và nhắc cả nhóm chạy lại `pip install -r requirements.txt`.

---

## 3. Quy Chuẩn Viết Code (Coding Conventions)

### 3.1. Đối với Backend, AI, DB & QA/QC (Python)
* **Đặt tên**:
  * Biến, hàm, tên file: `snake_case` (VD: `verify_gps_checkin`, `invite_code`).
  * Class (SQLAlchemy Models, Pydantic Schemas): `PascalCase` (VD: `TripMember`, `ReplanFeedbackRequest`).
  * Hằng số cấu hình: `UPPER_SNAKE_CASE` (VD: `MAX_CHECKIN_RADIUS_METERS = 300`).
* **Type Hints & Docstring bắt buộc**: Mọi hàm viết trong `modules/` và `queries.py` phải ghi rõ kiểu dữ liệu đầu vào/đầu ra và 1 dòng chú thích mục đích hàm:
  ```python
  def check_geofence(user_lat: float, user_lng: float, target_lat: float, target_lng: float) -> bool:
      """Kiểm tra tọa độ GPS của thành viên có nằm trong bán kính <= 300m của điểm đến không."""
  ```
* **Đường dẫn Import**: Luôn dùng đường dẫn tuyệt đối tính từ `app.` (khi đứng tại thư mục `backend/`):
  * ✅ Đúng: `from app.database.models import Trip, TripMember`
  * ❌ Sai: `from ..database.models import Trip`

### 3.2. Đối với Mobile Frontend (Vite 8 MPA + Capacitor 8 Android)
* **Đặt tên & Cấu trúc**:
  * Màn hình HTML (`frontend/src/screens/{auth,trip,finance,account}/`): `snake_case.html` (VD: `plan.html`, `proposal.html`, `itinerary.html`, `edit_plan.html`).
  * Component dùng chung (`frontend/src/js/components/`): `PascalCase.js` (VD: `Header.js`, `BottomBar.js`, `LovedModal.js`).
  * Service / Controller / Biến JS: `camelCase` cho hàm & state (VD: `handleApplyTrip`, `generateTripPlan`), `kebab-case.js` cho module lõi (`api-client.js`, `auth-storage.js`).
* **Quản lý Theme & API**:
  * Tuyệt đối không gõ cứng (hardcode) địa chỉ IP/URL của Backend vào từng màn hình; gọi tập trung qua `frontend/src/js/core/config.js` & `api-client.js` (hỗ trợ `VITE_API_BASE_URL`, `VITE_USE_MOCK_API` và `localStorage` override).
  * Sử dụng thống nhất bảng màu thương hiệu trong `frontend/src/css/base.css`: Xanh lá rừng đậm (`#1E3F20`), Xanh ngọc chủ đạo (`#0B8457`), Kem ấm (`#F8F7F2`), Vàng đồng (`#D4AF37`).
  * Chi tiết cách chạy Web Dev/Preview, chuyển `MOCK ↔ REAL_API` và build APK xem tại [`frontend/README.md`](frontend/README.md).

---

## 4. Quy Chuẩn Giao Tiếp API & Bảo Mật (.env)

* **An toàn API Keys**:
  * **Tuyệt đối không commit file `.env` lên GitHub.**
  * Khi thêm biến môi trường mới (VD: `GEMINI_API_KEY`, `OPENWEATHER_API_KEY`), chỉ thêm tên biến rỗng vào `.env.example` và gửi key thật qua nhóm chat nội bộ.
* **Chuẩn phản hồi lỗi (Error Response)**:
  * Mọi lỗi trả về từ Backend đều tuân theo định dạng chuẩn: `{"detail": "Mô tả lỗi rõ ràng bằng tiếng Việt"}` kèm HTTP Status Code chính xác (`200` OK, `400` Bad Request, `401` Unauthorized, `403` Forbidden - Không thuộc nhóm, `404` Not Found, `429` Too Many Requests - Chặn spam AI).

---

## 5. Hướng Dẫn Chạy Toàn Bộ Dự Án (Backend + Frontend + Android)

### 5.1. Yêu cầu môi trường
* **Backend:** Python 3.10+ và `pip`
* **Frontend Web:** Node.js LTS (v18+ khuyến nghị) và `npm`
* **Mobile Android (tùy chọn):** JDK 17+, Android Studio (Android SDK & Emulator)

### 5.2. Bước 1 — Khởi chạy Backend (FastAPI)

Mở Terminal (Windows PowerShell hoặc CMD) tại thư mục gốc dự án:

```powershell
# 1. Di chuyển vào thư mục backend
cd backend

# 2. Tạo và kích hoạt môi trường ảo (khuyến nghị)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
# (Nếu dùng CMD: .\.venv\Scripts\activate.bat)

# 3. Cài đặt thư viện Python
pip install -r requirements.txt

# 4. Tạo file cấu hình .env từ mẫu (chỉnh sửa API keys nếu cần)
Copy-Item .env.example .env

# 5. Nạp dữ liệu địa điểm & demo mẫu vào Database (SQLite mặc định)
python app/database/seed.py

# 6. Khởi chạy FastAPI server
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

* **API Server:** `http://localhost:8000`
* **Swagger UI (tài liệu API):** `http://localhost:8000/docs`

> **Lưu ý SQLite mặc định:** Trong `.env.example`, `DATABASE_URL=sqlite:///./tripwise_dalat.db` đã được cấu hình sẵn để chạy ngay trên máy cục bộ mà không cần cài PostgreSQL. Nếu dùng AI thật, nhớ điền `GEMINI_API_KEY`, `OPENWEATHER_API_KEY`, `GOOGLE_MAPS_API_KEY` và `JWT_SECRET_KEY` trong `backend/.env`.

### 5.3. Bước 2 — Khởi chạy Frontend (Vite MPA)

Mở một cửa sổ Terminal thứ hai tại thư mục gốc dự án:

```powershell
# 1. Di chuyển vào thư mục frontend
cd frontend

# 2. Cài đặt dependencies
npm install

# 3. (Tùy chọn) Kết nối Backend thật vừa bật ở Bước 1:
#    Sao chép .env.example thành .env.local rồi đặt:
#    VITE_USE_MOCK_API=false
#    VITE_API_BASE_URL=http://localhost:8000
Copy-Item .env.example .env.local

# 4. Khởi chạy Vite Dev Server
npm run dev
```

* **Địa chỉ Web App:** `http://localhost:5173/` *(tự chuyển hướng sang `src/screens/auth/intro.html`)*
* **Khuyên dùng khi xem trên trình duyệt máy tính:** Nhấn `F12` → bật **Device Toolbar** (`Ctrl + Shift + M`) và chọn khung Mobile `393 × 852`.
* **Chế độ Mock Mode độc lập:** Nếu chưa bật Backend, đặt `VITE_USE_MOCK_API=true` (hoặc không tạo `.env.local`) để trải nghiệm đầy đủ giao diện bằng dữ liệu mẫu.
* **Tài khoản test mẫu:** `linh.nguyen@tripwise.vn` / Mật khẩu: `TripWise@2026`.
* **Lưu ý PowerShell:** Nếu Windows chặn script `npm.ps1`, dùng `npm.cmd run dev` (hoặc chạy trên CMD).

### 5.4. Bước 3 — Build Production & Đồng bộ Capacitor Android (Tùy chọn)

```powershell
cd frontend

# Build production (dist/) và đồng bộ sang dự án Android
npm run android:build

# Mở dự án Android bằng Android Studio
npx cap open android
```

Hoặc build trực tiếp file APK Debug bằng Gradle (khi đã cài JDK 17+ & Android SDK):

```powershell
cd frontend\android
.\gradlew.bat assembleDebug
```

* File APK đầu ra: `frontend\android\app\build\outputs\apk\debug\app-debug.apk`.
* Xem hướng dẫn chi tiết hơn về chuyển đổi `MOCK ↔ REAL_API` và cấu hình IP LAN cho thiết bị Android thật tại [`frontend/README.md`](frontend/README.md).

### 5.5. Bước 4 — Chạy kiểm thử tự động (QA)

```powershell
# Kiểm thử Backend
cd backend
pytest

# Kiểm thử E2E Frontend (Tuần 1 → Tuần 4)
cd ..\frontend
node tests/week4/test_e2e_week4_full.mjs
```
