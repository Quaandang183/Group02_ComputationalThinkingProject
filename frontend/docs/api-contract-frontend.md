# TripWise — Frontend API Contract (Tuần 2: Auth & Core AI Planning)

- **Phiên bản Contract:** `v1.0` (Week 2 Milestone)
- **Phạm vi:** Toàn bộ luồng **Authentication** và **Core AI Planning** (`Generate → Preview → Re-plan Feedback → Apply → Itinerary`).
- **Đối chiếu Backend:** Đã rà soát thư mục `backend/` (`backend/main.py`, `backend/app/api/trip_routes.py`, `backend/app/modules/planning/json_schemas.py`, `backend/app/database/models.py`). Hiện tại các file Backend mới ở dạng khung trống (scaffold), do đó tài liệu này đóng vai trò **Source of Truth** để Frontend phát triển độc lập với `src/js/services/mock-data.js` và bàn giao khớp 1-1 cho đội Backend (FastAPI + Pydantic).
- **File dữ liệu Mock đồng bộ 100%:** `frontend/src/js/services/mock-data.js`

---

## 1. Quy ước chung (Conventions)

| Hạng mục | Quy chuẩn |
| :--- | :--- |
| **Base URL** | Đọc từ biến môi trường `VITE_API_BASE_URL` (mặc định local FastAPI: `http://127.0.0.1:8000`; Android thật dùng IP LAN: `http://192.168.x.x:8000`). |
| **API Prefix** | `/api/v1` |
| **Định dạng dữ liệu** | `application/json; charset=utf-8` |
| **Xác thực (Auth)** | JWT Bearer Token qua header `Authorization: Bearer <access_token>` |
| **Định dạng thời gian** | Ngày: `YYYY-MM-DD`; Giờ: `HH:mm` (24h); Timestamp: ISO-8601 có múi giờ (`+07:00`). |
| **Đơn vị tiền tệ** | Số nguyên `VND` (ví dụ: `6000000`, không chứa dấu chấm/phẩy). |
| **Đường dẫn ảnh Mock** | Do các màn hình nằm trong `src/screens/{auth,trip,finance,account}/*.html` (cách `src/` 2 cấp), mọi `image_url` / `avatar_url` trong dữ liệu Mock dùng đường dẫn tương đối `../../images/destinations/...` và `../../images/avatars/...` khớp 100% tệp thật tại `frontend/src/images/`. Khi nối Backend thật, Backend có thể trả URL tuyệt đối (`https://...`) hoặc đường dẫn tương đối chuẩn này. |

---

## 2. Nhóm Auth Endpoints

### 2.1 Đăng ký tài khoản — `POST /api/v1/auth/register`

- **Màn hình sử dụng:** `src/screens/auth/register.html`
- **Auth Header:** Không yêu cầu

#### Request JSON
```json
{
  "email": "linh.nguyen@tripwise.vn",
  "password": "TripWise@2026",
  "full_name": "Linh Nguyễn"
}
```

#### Response JSON (`201 Created`)
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.mock_tripwise_jwt_token_week2",
  "token_type": "bearer",
  "expires_in": 86400,
  "user": {
    "user_id": "usr_01JTRIPWISE001",
    "email": "linh.nguyen@tripwise.vn",
    "full_name": "Linh Nguyễn",
    "avatar_url": "../../images/avatars/avatar.png",
    "created_at": "2026-11-27T08:00:00+07:00",
    "preferences": {
      "travel_styles": [
        "Thiên nhiên",
        "Cà phê chill",
        "Ẩm thực bản địa",
        "Văn hóa"
      ],
      "pace": "moderate",
      "budget_tier": "mid_range",
      "dietary_notes": "Thích đặc sản địa phương, ít ăn cay"
    },
    "stats": {
      "total_trips": 3,
      "active_trips": 1,
      "saved_places": 12
    }
  }
}
```

---

### 2.2 Đăng nhập — `POST /api/v1/auth/login`

- **Màn hình sử dụng:** `src/screens/auth/login.html`
- **Auth Header:** Không yêu cầu
- **Lưu ý:** Chấp nhận `email` (chuẩn JSON). Nếu Backend triển khai OAuth2 form thì có thể nhận thêm alias `username` mang giá trị email.

#### Request JSON
```json
{
  "email": "linh.nguyen@tripwise.vn",
  "password": "TripWise@2026"
}
```

#### Response JSON (`200 OK`)
Trả về cùng cấu trúc với `POST /api/v1/auth/register` (`access_token`, `token_type`, `expires_in`, `user`).

---

### 2.3 Lấy thông tin người dùng hiện tại — `GET /api/v1/auth/me`

- **Màn hình sử dụng:** `Header` toàn cục, `src/screens/trip/home.html`, `src/screens/account/profile.html`
- **Auth Header:** `Authorization: Bearer <access_token>` (Bắt buộc)

#### Response JSON (`200 OK`)
```json
{
  "user_id": "usr_01JTRIPWISE001",
  "email": "linh.nguyen@tripwise.vn",
  "full_name": "Linh Nguyễn",
  "avatar_url": "../../images/avatars/avatar.png",
  "created_at": "2026-11-27T08:00:00+07:00",
  "preferences": {
    "travel_styles": [
      "Thiên nhiên",
      "Cà phê chill",
      "Ẩm thực bản địa",
      "Văn hóa"
    ],
    "pace": "moderate",
    "budget_tier": "mid_range",
    "dietary_notes": "Thích đặc sản địa phương, ít ăn cay"
  },
  "stats": {
    "total_trips": 3,
    "active_trips": 1,
    "saved_places": 12
  }
}
```

---

## 3. Nhóm Core AI Planning Endpoints

Luồng trạng thái chuẩn:
`plan.html (POST /trips/generate)` ➔ `proposal.html (status: DRAFT)` ➔ `suggestion.html / Feedback Sheet (POST /trips/{trip_id}/replan-feedback)` ➔ `proposal.html (DRAFT mới)` ➔ `POST /trips/{trip_id}/apply` ➔ `itinerary.html (status: ACTIVE)`.

---

### 3.1 Tạo đề xuất lịch trình AI — `POST /api/v1/trips/generate`

- **Màn hình sử dụng:** `src/screens/trip/plan.html` ➔ chuyển sang `src/screens/trip/proposal.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "destination": "Đà Lạt, Lâm Đồng",
  "start_date": "2026-12-12",
  "end_date": "2026-12-14",
  "budget": 6000000,
  "num_people": 2,
  "travel_style": ["Cà phê chill", "Thiên nhiên", "Ẩm thực bản địa", "Văn hóa"],
  "preferences": ["Tránh nơi quá đông", "Ưu tiên ngắm hoàng hôn"],
  "notes": "Không dậy quá sớm trước 7h30, ưu tiên homestay có view đồi thông"
}
```

| Trường Request | Kiểu | Bắt buộc | Mô tả |
| :--- | :--- | :---: | :--- |
| `destination` | `string` | Có | Thành phố / điểm đến du lịch |
| `start_date` | `string` (`YYYY-MM-DD`) | Có | Ngày khởi hành |
| `end_date` | `string` (`YYYY-MM-DD`) | Có | Ngày kết thúc (`>= start_date`) |
| `budget` | `number` | Có | Tổng ngân sách dự kiến (VND, `> 0`) |
| `num_people` | `integer` | Có | Số lượng thành viên (`>= 1`) |
| `travel_style` | `string[]` | Có | Danh sách tag phong cách du lịch chính |
| `preferences` | `string[]` | Không | Danh sách sở thích ưu tiên bổ sung |
| `notes` | `string` | Không | Ràng buộc mềm nhập tự do từ người dùng |

#### Response JSON (`201 Created`)
```json
{
  "trip_id": "trip_dalat_20261212_01",
  "status": "DRAFT",
  "revision": 1,
  "title": "Đà Lạt Săn Mây & Cà Phê Chill 3N2Đ",
  "destination": "Đà Lạt, Lâm Đồng",
  "cover_image_url": "../../images/destinations/dest_dalat.png",
  "start_date": "2026-12-12",
  "end_date": "2026-12-14",
  "num_people": 2,
  "travel_style": ["Cà phê chill", "Thiên nhiên", "Ẩm thực bản địa", "Văn hóa"],
  "preferences": ["Tránh nơi quá đông", "Ưu tiên ngắm hoàng hôn"],
  "notes": "Không dậy quá sớm trước 7h30, ưu tiên homestay có view đồi thông",
  "match_score": 91,
  "applied_at": null,
  "budget_summary": {
    "currency": "VND",
    "total_budget": 6000000,
    "total_estimated": 5580000,
    "remaining_budget": 420000,
    "per_person_estimated": 2790000,
    "categories": [
      {
        "key": "accommodation",
        "label": "Lưu trú",
        "allocated": 2000000,
        "estimated": 1900000,
        "percentage": 34
      },
      {
        "key": "food",
        "label": "Ăn uống",
        "allocated": 1500000,
        "estimated": 1420000,
        "percentage": 25
      },
      {
        "key": "tickets",
        "label": "Vé tham quan",
        "allocated": 600000,
        "estimated": 540000,
        "percentage": 10
      },
      {
        "key": "transport",
        "label": "Di chuyển",
        "allocated": 800000,
        "estimated": 760000,
        "percentage": 14
      },
      {
        "key": "shopping_cafe",
        "label": "Mua sắm/Cà phê",
        "allocated": 600000,
        "estimated": 560000,
        "percentage": 10
      },
      {
        "key": "contingency",
        "label": "Dự phòng",
        "allocated": 500000,
        "estimated": 400000,
        "percentage": 7
      }
    ]
  },
  "feasibility_warnings": [
    {
      "warning_id": "warn_01",
      "type": "WEATHER",
      "severity": "MEDIUM",
      "day_number": 1,
      "item_id": "item_d1_03",
      "title": "Khả năng mưa rào nhẹ sau 15:00",
      "message": "Dự báo chiều Ngày 1 khu vực Hồ Xuân Hương có 65% xác suất mưa rào nhẹ.",
      "suggestion": "Nên mang áo khoác chống nước hoặc đổi sang điểm tham quan trong nhà có mái che."
    },
    {
      "warning_id": "warn_02",
      "type": "OPENING_HOURS",
      "severity": "LOW",
      "day_number": 1,
      "item_id": "item_d1_01",
      "title": "Lưu ý giờ đóng cửa buổi trưa",
      "message": "Dinh III Bảo Đại tạm ngưng bán vé từ 11:30 đến 13:30.",
      "suggestion": "Nên có mặt trước 09:00 để tham quan trọn vẹn khuôn viên."
    }
  ],
  "checklist": [
    {
      "checklist_id": "chk_01",
      "category": "Thời tiết",
      "label": "Áo khoác giữ ấm & ô gấp gọn",
      "reason": "Nhiệt độ tối Đà Lạt xuống 15°C và chiều Ngày 1 có mưa rào nhẹ.",
      "checked": false
    },
    {
      "checklist_id": "chk_02",
      "category": "Trang phục",
      "label": "Giày thể thao chống trượt",
      "reason": "Phù hợp đi bộ khu vực Thác Datanla và đồi thông có sương ẩm.",
      "checked": false
    },
    {
      "checklist_id": "chk_03",
      "category": "Giấy tờ",
      "label": "CCCD & Bằng lái xe máy",
      "reason": "Cần thiết khi nhận phòng homestay và thuê xe máy di chuyển.",
      "checked": false
    },
    {
      "checklist_id": "chk_04",
      "category": "Thiết bị",
      "label": "Sạc dự phòng 10.000mAh",
      "reason": "Đảm bảo pin cho bản đồ GPS và chụp ảnh cả ngày.",
      "checked": false
    }
  ],
  "rejection_reason_chips": [
    "Phòng chưa đủ rộng",
    "Không gian chưa chill",
    "Quá đông đúc",
    "Di chuyển hơi dày",
    "Chi phí hơi sát ngân sách",
    "Muốn thêm điểm văn hóa địa phương"
  ],
  "days": [
    {
      "day_number": 1,
      "date": "2026-12-12",
      "theme": "Di sản kiến trúc & Ẩm thực phố núi",
      "weather_forecast": {
        "condition": "Nắng nhẹ, có mưa rào sau 15:00",
        "icon": "rain_light",
        "temp_min_c": 15,
        "temp_max_c": 24,
        "rain_probability": 65
      },
      "items": [
        {
          "item_id": "item_d1_01",
          "start_time": "08:30",
          "end_time": "10:30",
          "place_id": "plc_dinh_3_bao_dai",
          "place_name": "Dinh III Bảo Đại",
          "category": "tickets",
          "address": "1 Triệu Việt Vương, Phường 4, TP. Đà Lạt",
          "estimated_cost": 80000,
          "duration_minutes": 120,
          "travel_time_minutes": 15,
          "cultural_note": "Biệt điện mùa hè của vị hoàng đế cuối cùng triều Nguyễn, mang đậm phong cách kiến trúc Art Deco Pháp thập niên 1930.",
          "image_url": "../../images/destinations/dest_temple.png",
          "latitude": 11.9304,
          "longitude": 108.4297
        },
        {
          "item_id": "item_d1_02",
          "start_time": "11:30",
          "end_time": "13:00",
          "place_id": "plc_lau_ga_tao_ngo",
          "place_name": "Lẩu gà lá é Tao Ngộ",
          "category": "food",
          "address": "5 Đường 3/4, Phường 3, TP. Đà Lạt",
          "estimated_cost": 320000,
          "duration_minutes": 90,
          "travel_time_minutes": 12,
          "cultural_note": "Món đặc sản kết hợp vị ngọt gà ta với mùi thơm the nhẹ của lá é Phú Yên, rất hợp tiết trời se lạnh cao nguyên.",
          "image_url": "../../images/destinations/place_cafe.png",
          "latitude": 11.9331,
          "longitude": 108.4455
        },
        {
          "item_id": "item_d1_03",
          "start_time": "14:30",
          "end_time": "16:30",
          "place_id": "plc_ho_xuan_huong",
          "place_name": "Dạo quanh Hồ Xuân Hương & Cà phê ven hồ",
          "category": "shopping_cafe",
          "address": "Đường Trần Quốc Toản, Phường 1, TP. Đà Lạt",
          "estimated_cost": 160000,
          "duration_minutes": 120,
          "travel_time_minutes": 10,
          "cultural_note": "Trái tim xanh giữa lòng thành phố sương mù, hình thành từ năm 1919 và gắn liền với nhịp sống chậm của người Đà Lạt.",
          "image_url": "../../images/destinations/dest_mountains.png",
          "latitude": 11.9404,
          "longitude": 108.4446
        }
      ]
    }
  ]
}
```

*(Chi tiết đầy đủ cả 3 ngày `Day 1`, `Day 2`, `Day 3` với đầy đủ các trường được khai báo nguyên vẹn trong `MOCK_GENERATED_TRIP_DRAFT` tại `src/js/services/mock-data.js`.)*

---

### 3.2 Tạo lại kế hoạch theo phản hồi chê — `POST /api/v1/trips/{trip_id}/replan-feedback`

- **Màn hình sử dụng:** `src/screens/trip/proposal.html` / `src/screens/trip/suggestion.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "selected_reasons": [
    "Quá đông đúc",
    "Không gian chưa chill"
  ],
  "custom_feedback": "Đổi điểm chiều ngày 1 sang nơi yên tĩnh có mái che vì dự báo có mưa, ưu tiên cà phê ngắm thung lũng.",
  "rejected_item_ids": [
    "item_d1_03",
    "item_d2_01"
  ]
}
```

| Trường Request | Kiểu | Bắt buộc | Mô tả |
| :--- | :--- | :---: | :--- |
| `selected_reasons` | `string[]` | Có | Các chip lý do người dùng chọn từ `rejection_reason_chips` |
| `custom_feedback` | `string` | Không | Phản hồi tự do bổ sung |
| `rejected_item_ids` | `string[]` | Không | Danh sách `item_id` cụ thể người dùng muốn thay thế |

#### Response JSON (`200 OK`)
Trả về đối tượng lịch trình `DRAFT` mới (`revision: 2`) với cùng schema của `POST /api/v1/trips/generate`, bổ sung thêm trường `replan_summary`:
```json
{
  "trip_id": "trip_dalat_20261212_01",
  "status": "DRAFT",
  "revision": 2,
  "match_score": 96,
  "replan_summary": "Đã thay Hồ Xuân Hương bằng Ga Đà Lạt & Bảo tàng Lâm Đồng (có mái che, yên tĩnh), đồng thời bổ sung Tiệm Cà Phê Túi Mơ To ngắm hoàng hôn.",
  "budget_summary": { "...": "đã cập nhật lại 6 khoản mục" },
  "feasibility_warnings": [ "...": "đã giảm cảnh báo mưa chiều Ngày 1" ],
  "checklist": [ "..." ],
  "rejection_reason_chips": [ "..." ],
  "days": [ "..." ]
}
```

---

### 3.3 Chốt áp dụng lịch trình chính thức — `POST /api/v1/trips/{trip_id}/apply`

- **Màn hình sử dụng:** `src/screens/trip/proposal.html` ➔ chuyển sang `src/screens/trip/itinerary.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{}
```

#### Response JSON (`200 OK`)
Trả về toàn bộ object lịch trình chính thức với:
- `status`: `"ACTIVE"`
- `applied_at`: `"2026-11-27T14:05:00+07:00"`
- Toàn bộ `budget_summary`, `feasibility_warnings`, `checklist`, `days` đã chốt.

---

### 3.4 Lấy chi tiết 1 chuyến đi — `GET /api/v1/trips/{trip_id}`

- **Màn hình sử dụng:** `src/screens/trip/itinerary.html`, `src/screens/trip/edit_plan.html`, `src/screens/trip/map.html`, `src/screens/finance/budget.html`
- **Auth Header:** `Authorization: Bearer <access_token>`
- **Response (`200 OK`):** Trả về toàn bộ object Trip chi tiết (khớp 100% schema của `MOCK_APPLIED_TRIP_ACTIVE`).

---

### 3.5 Lấy danh sách chuyến đi của user — `GET /api/v1/trips`

- **Màn hình sử dụng:** `src/screens/trip/home.html`, `src/screens/account/profile.html`
- **Auth Header:** `Authorization: Bearer <access_token>`
- **Query Params (tùy chọn):** `?status=ACTIVE|DRAFT|COMPLETED&limit=20&offset=0`

#### Response JSON (`200 OK`)
```json
{
  "total": 3,
  "items": [
    {
      "trip_id": "trip_dalat_20261212_01",
      "status": "ACTIVE",
      "title": "Đà Lạt Di Sản, Cà Phê Chill & Hoàng Hôn 3N2Đ",
      "destination": "Đà Lạt, Lâm Đồng",
      "cover_image_url": "../../images/destinations/dest_dalat.png",
      "start_date": "2026-12-12",
      "end_date": "2026-12-14",
      "num_people": 2,
      "match_score": 96,
      "total_budget": 6000000,
      "total_estimated": 5460000,
      "days_count": 3,
      "applied_at": "2026-11-27T14:05:00+07:00"
    }
  ]
}
```

---

## 4. Bảng mã lỗi chuẩn (Standard Error Responses)

Mọi lỗi từ API Backend hoặc tầng `api-client` trên Frontend đều chuẩn hóa về cấu trúc thống nhất:

```json
{
  "error": {
    "code": "<ERROR_CODE>",
    "message": "<Thông điệp tiếng Việt thân thiện hiển thị cho người dùng>",
    "details": []
  }
}
```

| HTTP Status | `error.code` | Trường hợp xảy ra | Ví dụ Response JSON |
| :---: | :--- | :--- | :--- |
| **400** | `BAD_REQUEST` | Ngân sách quá thấp không đủ chi trả tối thiểu cho số ngày & số người. | `{ "error": { "code": "BAD_REQUEST", "message": "Ngân sách 500.000đ quá thấp cho chuyến đi 3 ngày 2 người tại Đà Lạt.", "details": [{ "field": "budget", "reason": "minimum_recommended_vnd: 2500000" }] } }` |
| **422** | `VALIDATION_ERROR` | Dữ liệu form sai định dạng (ngày về trước ngày đi, ngân sách âm, email sai). | `{ "error": { "code": "VALIDATION_ERROR", "message": "Dữ liệu đầu vào chưa hợp lệ. Vui lòng kiểm tra lại ngày đi và ngân sách.", "details": [{ "field": "end_date", "reason": "end_date phải lớn hơn hoặc bằng start_date" }, { "field": "budget", "reason": "budget phải là số dương" }] } }` |
| **401** | `UNAUTHORIZED` | Thiếu JWT token, token sai chữ ký hoặc đã hết hạn. | `{ "error": { "code": "UNAUTHORIZED", "message": "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại để tiếp tục.", "details": [] } }` |
| **403** | `FORBIDDEN` | Người dùng không phải thành viên của chuyến đi hoặc không có quyền thao tác. | `{ "error": { "code": "FORBIDDEN", "message": "Bạn không thuộc nhóm chuyến đi này nên không thể thực hiện thao tác.", "details": [] } }` |
| **404** | `NOT_FOUND` | Không tìm thấy `trip_id`, `invite_code`, `item_id` hoặc `notification_id`. | `{ "error": { "code": "NOT_FOUND", "message": "Mã mời hoặc chuyến đi không tồn tại hoặc đã hết hạn.", "details": [] } }` |
| **409** | `CONFLICT` | Xung đột trạng thái (đã check-in tại điểm này rồi, hoặc đã tham gia nhóm trước đó). | `{ "error": { "code": "CONFLICT", "message": "Bạn đã check-in tại địa điểm này rồi.", "details": [] } }` |
| **429** | `RATE_LIMIT_EXCEEDED` | Người dùng gọi tạo/tạo lại kế hoạch AI quá nhanh (Rate Limit). | `{ "error": { "code": "RATE_LIMIT_EXCEEDED", "message": "Bạn thao tác hơi nhanh. Vui lòng thử lại sau 45 giây.", "retry_after": 45, "details": [] } }` |
| **500** | `INTERNAL_SERVER_ERROR` | Lỗi hệ thống máy chủ hoặc LLM/API bên thứ 3 gặp sự cố. | `{ "error": { "code": "INTERNAL_SERVER_ERROR", "message": "Hệ thống lập kế hoạch AI đang tạm bận. Vui lòng thử lại sau ít phút.", "details": [] } }` |
| **0** *(Client)* | `NETWORK_ERROR` | Thiết bị mất mạng hoặc FastAPI Backend chưa khởi chạy. | `{ "error": { "code": "NETWORK_ERROR", "message": "Không thể kết nối tới máy chủ TripWise. Đang chuyển sang chế độ dữ liệu mẫu ngoại tuyến.", "details": [] } }` |
| **408** *(Client)* | `TIMEOUT` | Quá thời gian chờ phản hồi từ máy chủ AI (`AbortController`). | `{ "error": { "code": "TIMEOUT", "message": "Yêu cầu quá thời gian chờ. Vui lòng kiểm tra kết nối và thử lại.", "details": [] } }` |

> **Tương thích FastAPI (`backend/app/core/security.py`):** `api-client.js` đọc được đồng thời cả chuẩn `{"error": {"code", "message", "details"}}` lẫn chuẩn `{"detail": "..."}` do FastAPI `HTTPException` trả về.

---

## 5. Nhóm API Tuần 3 — Cộng tác Nhóm, GPS Check-in, Smart Notice, Chỉnh sửa & Khám phá Văn hóa

> **Đối chiếu Backend (`backend/app/database/models.py`):** Các bảng ORM `Trip`, `TripMember` (`invite_code`, `role`, `joined_at`), `ActivityCheckin` (`UniqueConstraint(itinerary_id, user_id)`), `Notification` (`type`, `title`, `message`, `action_payload`, `is_read`, `created_at`), `Itinerary`, và `Place` (`latitude`, `longitude`, `open_time`, `close_time`, `ticket_price`, `is_indoor`, `cultural_note`, `rating_score`) đã được định nghĩa sẵn trong Backend; các router `backend/app/api/trip_routes.py` và `culture_routes.py` hiện đang là file khung chờ triển khai.

---

### 5.1 Gom nhóm — Tạo/Lấy mã mời (`POST /api/v1/trips/{trip_id}/invite`)

- **Màn hình sử dụng:** `src/screens/trip/itinerary.html`, `src/screens/trip/home.html`
- **Auth Header:** `Authorization: Bearer <access_token>` (Chủ chuyến đi hoặc thành viên hợp lệ)
- **Request JSON:** `{}` (tùy chọn `{ "expires_in_hours": 72 }`)

#### Response JSON (`200 OK` / `201 Created`)
```json
{
  "trip_id": "trip_dalat_20261212_01",
  "invite_code": "TW-DL88",
  "invite_link": "https://tripwise.app/join/TW-DL88",
  "deep_link": "tripwise://join/TW-DL88",
  "expires_at": "2026-12-11T23:59:59+07:00",
  "members": [
    {
      "user_id": "usr_linh_001",
      "full_name": "Linh Nguyễn",
      "avatar_url": "../../images/avatars/avatar.png",
      "role": "OWNER",
      "joined_at": "2026-11-27T14:05:00+07:00"
    },
    {
      "user_id": "usr_minh_002",
      "full_name": "Minh Quân",
      "avatar_url": "../../images/avatars/render_1171_2075.png",
      "role": "MEMBER",
      "joined_at": "2026-11-28T09:15:00+07:00"
    }
  ]
}
```

- **Error Responses:** `401 UNAUTHORIZED`, `403 FORBIDDEN` (không phải thành viên chuyến đi), `404 NOT_FOUND` (không tìm thấy `trip_id`).

---

### 5.2 Gom nhóm — Tham gia chuyến đi qua mã mời (`POST /api/v1/trips/join/{invite_code}`)

- **Màn hình sử dụng:** `src/screens/trip/home.html`, `src/screens/trip/itinerary.html`
- **Auth Header:** `Authorization: Bearer <access_token>`
- **Path Param:** `invite_code` (VD: `TW-DL88`, không phân biệt hoa/thường)
- **Request JSON:** `{}`

#### Response JSON (`200 OK`)
```json
{
  "trip_id": "trip_dalat_20261212_01",
  "joined": true,
  "trip_summary": {
    "trip_id": "trip_dalat_20261212_01",
    "status": "ACTIVE",
    "title": "Đà Lạt Di Sản, Cà Phê Chill & Hoàng Hôn 3N2Đ",
    "destination": "Đà Lạt, Lâm Đồng",
    "cover_image_url": "../../images/destinations/dest_dalat.png",
    "start_date": "2026-12-12",
    "end_date": "2026-12-14",
    "num_people": 3,
    "days_count": 3
  },
  "members": [
    {
      "user_id": "usr_linh_001",
      "full_name": "Linh Nguyễn",
      "avatar_url": "../../images/avatars/avatar.png",
      "role": "OWNER",
      "joined_at": "2026-11-27T14:05:00+07:00"
    },
    {
      "user_id": "usr_minh_002",
      "full_name": "Minh Quân",
      "avatar_url": "../../images/avatars/render_1171_2075.png",
      "role": "MEMBER",
      "joined_at": "2026-11-28T09:15:00+07:00"
    }
  ]
}
```

- **Error Responses:** `400 BAD_REQUEST` (mã mời hết hạn), `401 UNAUTHORIZED`, `404 NOT_FOUND` (mã mời không tồn tại), `409 CONFLICT` (user đã là thành viên chuyến đi này).

---

### 5.3 GPS Check-in tại điểm đến (`<= 300m`) — `POST /api/v1/trips/{trip_id}/items/{item_id}/checkin`

- **Màn hình sử dụng:** `src/screens/trip/itinerary.html`, `src/screens/trip/map.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "latitude": 11.9306,
  "longitude": 108.4299,
  "accuracy_meters": 18
}
```

#### Response JSON (`200 OK`)
```json
{
  "trip_id": "trip_dalat_20261212_01",
  "item_id": "item_d1_01",
  "checked_in": true,
  "checked_in_at": "2026-12-12T08:42:00+07:00",
  "distance_meters": 31,
  "checked_in_count": 2,
  "total_members": 3,
  "progress_label": "2/3 thành viên đã check-in",
  "time_status": "ON_TIME",
  "schedule_adjusted": false,
  "updated_items": []
}
```

> Nếu `time_status === "DELAYED"` và hệ thống tự động lùi giờ các điểm tiếp theo trong ngày, `schedule_adjusted: true` và `updated_items` chứa mảng các item có `start_time` / `end_time` đã điều chỉnh.

#### Error Responses
- **`400 BAD_REQUEST` / `422 VALIDATION_ERROR` (Ngoài bán kính `300m`):**
  ```json
  {
    "error": {
      "code": "CHECKIN_OUT_OF_RANGE",
      "message": "Bạn đang cách Dinh III Bảo Đại khoảng 640m (yêu cầu trong bán kính 300m để check-in).",
      "details": [
        { "field": "distance_meters", "actual": 640, "max_allowed": 300 }
      ]
    }
  }
  ```
- **`409 CONFLICT` (Chống check-in trùng):**
  ```json
  {
    "error": {
      "code": "ALREADY_CHECKED_IN",
      "message": "Bạn đã check-in tại Dinh III Bảo Đại trước đó rồi.",
      "details": []
    }
  }
  ```
- **`401 UNAUTHORIZED`**, **`403 FORBIDDEN`**, **`429 RATE_LIMIT_EXCEEDED`**.

---

### 5.4 Smart Notice — Danh sách thông báo (`GET /api/v1/notifications?trip_id=...`)

- **Màn hình sử dụng:** `src/screens/trip/home.html`, `src/screens/trip/itinerary.html`, `src/screens/trip/suggestion.html`
- **Auth Header:** `Authorization: Bearer <access_token>`
- **Query Params:** `?trip_id=<trip_id>&unread_only=false`

#### Response JSON (`200 OK`)
```json
{
  "unread_count": 2,
  "notifications": [
    {
      "notification_id": "ntf_weather_01",
      "trip_id": "trip_dalat_20261212_01",
      "type": "WEATHER_ALERT",
      "title": "Cảnh báo mưa rào lúc 15:00 tại Hồ Xuân Hương",
      "message": "Dự báo có mưa rào 75% vào buổi chiều Ngày 1. TripWise gợi ý chuyển sang Bảo tàng Lâm Đồng (trong nhà) cách đó 1,8 km.",
      "is_read": false,
      "created_at": "2026-12-12T10:15:00+07:00",
      "action_required": true,
      "conflict_payload": {
        "item_id": "item_d1_03_v2",
        "reason": "WEATHER_RAIN",
        "suggested_place": {
          "place_id": "plc_bao_tang_lam_dong",
          "place_name": "Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu",
          "category": "culture",
          "address": "4 Hùng Vương, Phường 10, TP. Đà Lạt",
          "latitude": 11.9462,
          "longitude": 108.4593,
          "estimated_cost": 60000,
          "is_indoor": true,
          "image_url": "../../images/destinations/place_bao_tang.png"
        }
      }
    }
  ]
}
```

- **Các giá trị `type` chuẩn:** `"WEATHER_ALERT" | "TRAFFIC_ALERT" | "GROUP_ACTIVITY" | "SCHEDULE_REMINDER"`.
- **Error Responses:** `401 UNAUTHORIZED`, `403 FORBIDDEN`.

---

### 5.5 Smart Notice — Đánh dấu đã đọc (`PATCH /api/v1/notifications/{notification_id}/read`)

- **Auth Header:** `Authorization: Bearer <access_token>`
- **Request JSON:** `{}`

#### Response JSON (`200 OK`)
```json
{
  "notification_id": "ntf_weather_01",
  "is_read": true,
  "read_at": "2026-12-12T10:20:00+07:00",
  "unread_count": 1
}
```

- **Error Responses:** `401 UNAUTHORIZED`, `404 NOT_FOUND`.

---

### 5.6 Smart Notice — Giải quyết xung đột thời tiết/giao thông (`POST /api/v1/trips/{trip_id}/resolve-conflict`)

- **Màn hình sử dụng:** `src/screens/trip/itinerary.html`, `src/screens/trip/suggestion.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "notification_id": "ntf_weather_01",
  "item_id": "item_d1_03_v2",
  "accept_alternative": true
}
```

#### Response JSON (`200 OK`)
```json
{
  "resolved": true,
  "notification_id": "ntf_weather_01",
  "replaced_item_id": "item_d1_03_v2",
  "summary": "Đã thay thế điểm ngoài trời bằng Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu (trong nhà) và đánh dấu thông báo đã xử lý.",
  "updated_trip": {
    "trip_id": "trip_dalat_20261212_01",
    "status": "ACTIVE",
    "days": []
  }
}
```

- **Error Responses:** `400 BAD_REQUEST`, `401 UNAUTHORIZED`, `403 FORBIDDEN`, `409 CONFLICT` (xung đột đã được xử lý trước đó), `429 RATE_LIMIT_EXCEEDED`.

---

### 5.7 Sửa lịch trình thủ công (`PUT /api/v1/trips/{trip_id}/manual-edit`)

- **Màn hình sử dụng:** `src/screens/trip/edit_plan.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "days": [
    {
      "day_number": 1,
      "date": "2026-12-12",
      "theme": "Di sản kiến trúc Pháp & Ga cổ trú mưa chill",
      "items": [
        {
          "item_id": "item_d1_01",
          "place_id": "plc_dinh_3_bao_dai",
          "place_name": "Dinh III Bảo Đại",
          "start_time": "08:30",
          "end_time": "10:30",
          "category": "tickets",
          "estimated_cost": 80000
        }
      ]
    }
  ]
}
```

#### Response JSON (`200 OK`)
```json
{
  "saved": true,
  "updated_trip": {
    "trip_id": "trip_dalat_20261212_01",
    "status": "ACTIVE",
    "days": []
  },
  "feasibility_warnings": [
    {
      "warning_id": "warn_manual_01",
      "type": "OPENING_HOURS",
      "severity": "MEDIUM",
      "day_number": 1,
      "item_id": "item_d1_01",
      "title": "Lưu ý khung giờ tham quan",
      "message": "Dinh III Bảo Đại đóng cửa lúc 17:00, hãy sắp xếp tham quan trước 16:00.",
      "suggestion": "Nên giữ lịch trình vào buổi sáng từ 08:30 – 10:30."
    }
  ]
}
```

- **Error Responses:** `400 BAD_REQUEST`, `401 UNAUTHORIZED`, `403 FORBIDDEN`, `422 VALIDATION_ERROR` (trùng giờ / giờ kết thúc < giờ bắt đầu).

---

### 5.8 Khám phá văn hóa & Địa điểm bản địa (`GET /api/v1/culture/explore`)

- **Màn hình sử dụng:** `src/screens/trip/home.html`, `src/screens/trip/map.html`, `src/screens/trip/edit_plan.html`
- **Auth Header:** `Authorization: Bearer <access_token>` *(hoặc public cho khách xem trước)*
- **Query Params:** `?destination=Đà Lạt&category=culture|food|nature|shopping_cafe|tickets&q=<từ khóa>`

#### Response JSON (`200 OK`)
```json
{
  "destination": "Đà Lạt, Lâm Đồng",
  "total": 6,
  "places": [
    {
      "place_id": "plc_dinh_3_bao_dai",
      "place_name": "Dinh III Bảo Đại",
      "category": "culture",
      "address": "1 Triệu Việt Vương, Phường 4, TP. Đà Lạt",
      "latitude": 11.9304,
      "longitude": 108.4297,
      "estimated_cost": 40000,
      "opening_hours": "07:30 - 17:00",
      "rating": 4.6,
      "is_indoor": true,
      "cultural_note": "Biệt điện mùa hè của vị hoàng đế cuối cùng triều Nguyễn, mang đậm phong cách kiến trúc Art Deco Pháp thập niên 1930.",
      "image_url": "../../images/destinations/dest_temple.png"
    }
  ]
}
```

- **Error Responses:** `400 BAD_REQUEST`, `422 VALIDATION_ERROR`, `429 RATE_LIMIT_EXCEEDED`.

---

## 6. API Chi Tiêu Nhóm & Tối Giản Công Nợ (Tuần 4)

### 6.1 Lấy danh sách khoản chi & tổng kết công nợ (`GET /api/v1/trips/{trip_id}/expenses`)

- **Màn hình sử dụng:** `src/screens/finance/spending.html`, `src/screens/finance/budget.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Response JSON (`200 OK`)
```json
{
  "trip_id": "trip_dalat_20261024_01",
  "currency": "VND",
  "total_expenses": 1050000,
  "total_budget": 6000000,
  "remaining_budget": 4950000,
  "expenses": [
    {
      "expense_id": "exp_01",
      "trip_id": "trip_dalat_20261024_01",
      "payer_id": "usr_01JTRIPWISE001",
      "title": "Lẩu gà lá é Tao Ngộ (Bữa trưa cả nhóm)",
      "amount": 450000,
      "category": "food",
      "itinerary_id": null,
      "split_type": "EQUAL",
      "created_at": "2026-10-24T12:30:00+07:00",
      "splits": [
        { "user_id": "usr_01JTRIPWISE001", "owed_amount": 150000, "is_settled": false },
        { "user_id": "usr_minh_002", "owed_amount": 150000, "is_settled": false },
        { "user_id": "usr_thao_003", "owed_amount": 150000, "is_settled": false }
      ]
    }
  ],
  "by_category": {
    "food": 450000,
    "shopping_cafe": 240000,
    "transport": 360000
  },
  "balances": [
    { "user_id": "usr_01JTRIPWISE001", "net_amount": 100000 },
    { "user_id": "usr_minh_002", "net_amount": 10000 },
    { "user_id": "usr_thao_003", "net_amount": -110000 }
  ],
  "transfers": [
    {
      "settlement_id": "stl_usr_thao_003__usr_01JTRIPWISE001",
      "from_user_id": "usr_thao_003",
      "to_user_id": "usr_01JTRIPWISE001",
      "amount": 100000,
      "is_settled": false
    },
    {
      "settlement_id": "stl_usr_thao_003__usr_minh_002",
      "from_user_id": "usr_thao_003",
      "to_user_id": "usr_minh_002",
      "amount": 10000,
      "is_settled": false
    }
  ],
  "members": []
}
```

- **Error Responses:** `401 UNAUTHORIZED`, `403 FORBIDDEN`, `404 NOT_FOUND`.

---

### 6.2 Thêm khoản chi mới & Tự động chia tiền (`POST /api/v1/trips/{trip_id}/expenses`)

- **Màn hình sử dụng:** `src/screens/finance/spending.html`
- **Auth Header:** `Authorization: Bearer <access_token>`

#### Request JSON
```json
{
  "title": "Cà phê Túi Mơ To",
  "amount": 100000,
  "payer_id": "usr_01JTRIPWISE001",
  "category": "shopping_cafe",
  "split_type": "EQUAL",
  "participant_ids": [
    "usr_01JTRIPWISE001",
    "usr_minh_002",
    "usr_thao_003"
  ]
}
```

- **Quy tắc chia tiền lẻ (`EQUAL`):** Dùng thuật toán chia nguyên + phân bổ phần dư (`base = floor(amount / n)`, `remainder = amount % n`, phân `+1 đ` cho `remainder` thành viên đầu theo thứ tự `user_id` tăng dần) — đảm bảo `sum(owed_amount) === amount` (ví dụ `100.000 ₫ / 3` = `33.334 ₫ + 33.333 ₫ + 33.333 ₫`).
- **Response JSON (`201 Created`):** Trả về `{ "expense": { ... }, ...expenses_summary }` giống mục `6.1`.
- **Error Responses:** `401 UNAUTHORIZED`, `403 FORBIDDEN`, `409 CONFLICT`, `422 VALIDATION_ERROR`.

---

### 6.3 Đánh dấu đã thanh toán (`Settle`) & Xóa khoản chi (Client + Optional Backend)

- **Đánh dấu đã thanh toán:** Lưu trạng thái `is_settled: true` theo `settlement_id` (`stl_<from_user_id>__<to_user_id>`) bền vững trong `localStorage` (và sẵn sàng gọi `PATCH /api/v1/trips/{trip_id}/settlements/{settlement_id}` khi Backend mở route).
- **Xóa khoản chi:** Gọi `DELETE /api/v1/trips/{trip_id}/expenses/{expense_id}` (ở Mock Mode xóa trực tiếp khỏi `localStorage` và tính lại bảng tối giản công nợ ngay lập tức).
