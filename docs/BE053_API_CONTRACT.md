# TripWise Backend API Contract — BE05.3: Automatic Transport & Accommodation Integration

> **Version:** BE05.3 (backward-compatible extension over BE02, BE03, BE04, BE04.5, BE05.2)
> **Base Path:** `/api/v1`
> **Timezone:** `Asia/Ho_Chi_Minh` (`+07:00`)
> **Currency:** `VND`

---

## 1. Tổng quan thay đổi

BE05.3 hoàn thiện luồng lập kế hoạch du lịch trọn gói từ nơi xuất phát đến khi trở về trên nền tảng kiến trúc `logistics_service` + `schedule_constraints` + `place_cost_service` hiện có (không tạo hệ thống logistics hoặc budget thứ hai):

1. **Tự động đề xuất phương tiện liên tỉnh khứ hồi** khi gọi `POST /api/v1/trips/generate` hoặc `POST /api/v1/trips/{trip_id}/generate` (đọc động từ `transport_reference.json` và `dalat_bus_routes.json` chỉ lấy `route_type == "intercity_bus"`).
2. **Tự động đề xuất cơ sở lưu trú phù hợp** bằng cách join `accommodation_reference.json` theo `place_id` với bảng `Place` đã xác minh (`verification_status == "verified"`), tính đúng số đêm thực tế sau chuyến xe qua đêm và số phòng/căn bằng `ceil(guest_count / capacity)`.
3. **Hỗ trợ khoảng giá vé phương tiện có giới hạn** (`price_min_per_person` / `price_max_per_person` → `total_cost_min` / `total_cost_max`, `cost_status: "RANGE"`), tích hợp trực tiếp vào `budget_summary` mà không làm trung bình giả và không cộng trùng.
4. **Bảo toàn tuyệt đối dữ liệu người dùng**: không ghi đè phương tiện/lưu trú đã nhập hoặc `CONFIRMED`, không tự động đặt vé/phòng, không bịa chuyến bay/tàu hỏa khi thiếu dữ liệu catalog.
5. **Đồng bộ Checklist & Assistant Context** an toàn dữ liệu riêng tư (ẩn PII/secret, bảo toàn custom checklist và trạng thái tick).

> **Lưu ý quan trọng:** `POST /api/v1/trips` (tạo chuyến đi thủ công) **giữ nguyên hành vi thủ công** (chỉ lưu `logistics_preferences` nếu client truyền lên để dùng khi gọi `POST /api/v1/trips/{trip_id}/generate`), không tự ý chèn phương tiện/lưu trú gợi ý khi client tạo trip thủ công.

---

## 2. Input Schema mở rộng (`CreateTripRequest`)

Áp dụng cho `POST /api/v1/trips` và `POST /api/v1/trips/generate`. Mọi trường mới đều **optional** và tương thích ngược hoàn toàn với client cũ.

### 2.1. `logistics_preferences` (optional object)

| Field | Type | Required | Default | Mô tả |
|---|---|---:|---|---|
| `departure_point` | `string \| null` (max 255) | Không | `null` | Điểm xuất phát cụ thể của nhóm (VD: `"Quận 1, TP.HCM"`). |
| `preferred_transport_mode` | `TransportMode \| null` | Không | `null` | Phương tiện mong muốn (`BUS`, `FLIGHT`, `TRAIN`, `PRIVATE_CAR`, `MOTORBIKE`, `OTHER`, `UNDECIDED`). |
| `preferred_departure_time` | `"HH:MM" \| null` | Không | `null` | Giờ khởi hành chiều đi mong muốn. |
| `preferred_return_time` | `"HH:MM" \| null` | Không | `null` | Giờ khởi hành chiều về mong muốn. |
| `preferred_accommodation_type` | `AccommodationType \| null` | Không | `null` | Loại lưu trú mong muốn (`HOMESTAY`, `HOTEL`, `HOSTEL`, `RESORT`, `VILLA`, `BUNGALOW`, `OTHER`). |
| `preferred_room_count` | `int \| null` (1..50) | Không | `null` | Số phòng/căn người dùng ưu tiên. |
| `preferred_room_capacity` | `int \| null` (1..20) | Không | `null` | Sức chứa/phòng nếu người dùng cung cấp sẵn. |
| `auto_recommend_transport` | `bool` | Không | `true` | Cho phép tự động đề xuất phương tiện còn thiếu khi generate. |
| `auto_recommend_accommodation` | `bool` | Không | `true` | Cho phép tự động đề xuất nơi lưu trú còn thiếu khi generate. |

### 2.2. Các trường mở rộng trên `TransportLegInput`

Áp dụng cho `transportation[]` trong `CreateTripRequest` và `TripLogisticsUpdateRequest`:

| Field | Type | Mô tả |
|---|---|---|
| `price_min_per_person` | `number \| null` (>= 0) | Giá vé tham khảo tối thiểu mỗi người (phải đi kèm `price_max_per_person` và `min <= max`, nếu thiếu một đầu trả `422`). |
| `price_max_per_person` | `number \| null` (>= 0) | Giá vé tham khảo tối đa mỗi người. |
| `meeting_time_source` | `MeetingTimeSource \| null` | `"SYSTEM_SUGGESTED"`, `"USER_PROVIDED"`, `"PROVIDER_CONFIRMED"`, `"UNKNOWN"`. |
| `lookup_url` | `string \| null` | Liên kết tra cứu nguồn tham khảo (chỉ cho phép `http://` hoặc `https://`). |
| `checked_at` | `string \| null` | Ngày kiểm tra dữ liệu tham khảo (VD: `"2026-12-17"`). |
| `source_name` | `string \| null` | Tên nguồn dữ liệu tham khảo. |

### 2.3. Phân biệt 3 mức độ dữ liệu từ người dùng

1. **Chỉ là sở thích** (`logistics_preferences` + không có `transportation`/`accommodations`): hệ thống tự đề xuất với `selection_state = "SUGGESTED"`, `booking_status = "NOT_BOOKED"`, `verification_status = "UNVERIFIED"`.
2. **Người dùng đã chọn phương tiện/lưu trú** (`transportation[]`/`accommodations[]` với `selection_state = "USER_SELECTED"` hoặc `fixed_events` thủ công): hệ thống **giữ nguyên**, không ghi đè.
3. **Người dùng đã xác nhận đặt vé/phòng** (`booking_status = "CONFIRMED"`): hệ thống **bảo toàn tuyệt đối** giá, trạng thái, và thời gian qua mọi lần generate, replan, hay Smart Notice.

### 2.4. Chuẩn hóa tên thành phố & xử lý thiếu `origin_city`

- Hỗ trợ alias: `TP.HCM`, `TP. Hồ Chí Minh`, `Hồ Chí Minh`, `HCM`, `Sài Gòn`, `Ho Chi Minh City` ↔ `Đà Lạt`, `Đà Lạt, Lâm Đồng`, `Da Lat`, `dalat`, cùng `Nha Trang`, `Hà Nội`, `Đà Nẵng`, `Cần Thơ`.
- **Không bao giờ mặc định** `origin_city = "TP.HCM"` hay `"Đà Lạt"`. Nếu request không gửi `origin_city`, hệ thống trả `recommendations.transport.status = "MISSING_ORIGIN"` cùng cảnh báo và giữ `transportation = []`.

---

## 3. Enums & Trạng thái

### 3.1. `recommendations.transport.status`

| Giá trị | Ý nghĩa |
|---|---|
| `RECOMMENDED` | Đã đề xuất phương tiện khứ hồi (hoặc chiều còn thiếu) từ catalog tham khảo. |
| `USER_PROVIDED_KEPT` | Giữ nguyên phương tiện hoặc lịch `fixed_events` do người dùng cung cấp / đã xác nhận. |
| `PRIVATE_VEHICLE` | Người dùng chọn `PRIVATE_CAR` hoặc `MOTORBIKE` → `booking_status = "NOT_REQUIRED"`, không tạo task đặt vé. |
| `MISSING_ORIGIN` | Thiếu `origin_city`; không tạo tuyến liên tỉnh giả. |
| `SAME_CITY` | Điểm xuất phát trùng điểm đến; không cần phương tiện liên tỉnh. |
| `MODE_UNAVAILABLE` | Phương tiện yêu cầu (`FLIGHT`/`TRAIN`/`OTHER`) chưa có dữ liệu catalog; **không bịa chuyến**, **không tự đổi sang xe khách**, trả `needs_user_confirmation = true` và danh sách `alternatives`. |
| `ROUTE_UNAVAILABLE` | Không có tuyến xe liên tỉnh phù hợp trong catalog cho cặp thành phố. |
| `SCHEDULE_UNAVAILABLE` | Tuyến có trong catalog nhưng thiếu giờ xuất bến cố định (hoặc chỉ có tần suất/khung giờ tham khảo); hệ thống **không tự tạo giờ chạy giả**, trả `needs_user_confirmation = true`. |
| `TRIP_TOO_SHORT` | Thời lượng chuyến đi quá ngắn cho tuyến khứ hồi (trả HTTP `422`, code `"TRIP_TOO_SHORT"`, **không tự kéo dài ngày**). |

### 3.2. `recommendations.accommodation.status`

| Giá trị | Ý nghĩa |
|---|---|
| `RECOMMENDED` | Đã đề xuất 1 cơ sở lưu trú chính + tối đa 2 phương án thay thế từ `Place` đã xác minh trong DB. |
| `USER_PROVIDED_KEPT` | Giữ nguyên lưu trú người dùng đã chọn / `CONFIRMED` / `CANCELLED` hoặc sự kiện `HOTEL_CHECKIN`/`HOTEL_CHECKOUT` thủ công. |
| `NOT_REQUIRED` | `accommodation_required = false`; không đề xuất nơi lưu trú và không tạo task checklist lưu trú. |
| `NO_NIGHTS_NEEDED` | Số đêm lưu trú thực tế = 0 (chuyến đi trong ngày hoặc không có đêm nghỉ tại điểm đến). |
| `NO_CANDIDATE` | Không có cơ sở lưu trú `verification_status == "verified"` trong DB khớp điểm đến. |
| `SCHEDULE_CONFLICT` | Giờ đến/về xung đột với khung giờ nhận/trả phòng tiêu chuẩn (VD: chuyến về `05:00`/`06:00` không đủ thời gian trả phòng + di chuyển ra bến trong khung giờ từ `06:00`, hoặc đến khuya sau `22:00` trên chuyến ngắn ngày); trả HTTP `422` (`LOGISTICS_TIME_CONFLICT`), không tự mặc định nhận phòng khuya hoặc trả phòng sớm. |

### 3.3. `booking_status`, `selection_state`, `verification_status`, `cost_status`

- `booking_status`: `"UNKNOWN" | "NOT_BOOKED" | "PENDING" | "CONFIRMED" | "CANCELLED" | "NOT_REQUIRED"`
- `selection_state`: `"SUGGESTED" | "USER_SELECTED" | "USER_CONFIRMED"`
- `verification_status`: `"UNVERIFIED" | "USER_CONFIRMED" | "PROVIDER_VERIFIED" | "UNKNOWN"`
- `cost_status`: `"CONFIRMED_MANUAL" | "EXACT" | "RANGE" | "LOWER_BOUND" | "INSUFFICIENT_DATA" | "UNKNOWN"`

> **Quy tắc bảo toàn nguồn gốc khi đổi `party_size` lúc regenerate (`POST /trips/{trip_id}/generate`):**
> - Tài nguyên tự động chưa đặt (`data_source = "CATALOG"`, `selection_state = "SUGGESTED"`, `booking_status = "NOT_BOOKED"`): tự động tính lại `passenger_count`, `guest_count`, `room_count`/`unit_count`, khoảng giá và `budget_summary` (hỗ trợ cả tăng lẫn giảm số người, giữ nguyên `room_count_source = "DERIVED_FROM_CAPACITY"`).
> - Tài nguyên người dùng đã chọn / `CONFIRMED` / `PENDING`: **không bao giờ tự sửa** số vé, số phòng hay tổng tiền; nếu số khách mới vượt sức chứa đã đặt, hệ thống cảnh báo cụ thể số khách chưa được bao phủ, đánh dấu chi phí bổ sung chưa biết (`has_unknown_costs = true`) và không khẳng định `within_budget_certain = true`.
> - `preferred_departure_time` / `preferred_return_time` chỉ là sở thích: nếu catalog không có giờ chạy trùng khớp, hệ thống giữ khung giờ gốc trong catalog, **không tự tạo giờ chạy giả** và **không tự dịch giờ chiều về để ép vừa `end_date`**, đồng thời phát cảnh báo yêu cầu kiểm tra trực tiếp nhà xe.

> **Cam kết trung thực dữ liệu:** Mọi đề xuất tự động từ catalog luôn có `booking_status = "NOT_BOOKED"`, `selection_state = "SUGGESTED"`, `verification_status = "UNVERIFIED"`, `price_verified = false`, `availability_verified = false`. Giờ tập trung do hệ thống tính luôn có `meeting_time_source = "SYSTEM_SUGGESTED"`. Không mặc định dịch vụ gửi hành lý, nhận phòng sớm hoặc trả phòng muộn.

---

## 4. Budget Summary mở rộng (`budget_summary`)

Ngoài toàn bộ các trường đã có ở BE03 & BE05.2, `budget_summary` bổ sung các tổng khoảng giá cho logistics (không làm thay đổi `actual_expenses_total`, `balances`, `transfers`, hay `ledger_version` của BE04.5):

| Field | Type | Mô tả |
|---|---|---|
| `transport_min_total` | `number` | Tổng tối thiểu chi phí phương tiện (cộng cả exact và min của range). |
| `transport_max_total` | `number \| null` | Tổng tối đa chi phí phương tiện (`null` nếu có chặng chưa rõ giá). |
| `accommodation_min_total` | `number` | Tổng tối thiểu chi phí lưu trú. |
| `accommodation_max_total` | `number \| null` | Tổng tối đa chi phí lưu trú (`null` nếu có lưu trú `LOWER_BOUND`/`UNKNOWN`/`INSUFFICIENT_DATA`). |
| `logistics_min_total` | `number` | `transport_min_total + accommodation_min_total`. |
| `logistics_max_total` | `number \| null` | `transport_max_total + accommodation_max_total` (nếu cả hai đều xác định được cận trên). |
| `estimated_min_total` | `number` | Tổng tối thiểu toàn chuyến (logistics + lịch tham quan, không cộng trùng lưu trú). |
| `estimated_max_total` | `number \| null` | Tổng tối đa toàn chuyến (`null` khi có bất kỳ khoản nào chưa rõ cận trên). |
| `within_budget_certain` | `bool \| null` | `true` (chắc chắn trong ngân sách), `false` (chắc chắn vượt), `null` (có khả năng vượt hoặc còn khoản chưa rõ giá). |

**Ví dụ kiểm chứng định lượng (4 người, 3N2Đ từ TP.HCM → Đà Lạt):**
- Xe Phương Trang khứ hồi: `4 × 2 × (290.000..350.000)` = `2.320.000 – 2.800.000 VND`.
- Nhà Gió Homestay (`homestay_dalat_001`): `ceil(4 / 2) = 2 phòng × 1 đêm × (450.000..850.000)` = `900.000 – 1.700.000 VND` (đêm 1 ngủ trên xe không tính thành đêm homestay!).
- Tổng logistics: `3.220.000 – 4.500.000 VND`.

---

## 5. Ví dụ JSON thực tế (4 người, 3 ngày 2 đêm TP.HCM → Đà Lạt)

### Request (`POST /api/v1/trips/generate`)

```json
{
  "title": "Đà Lạt 3N2Đ từ TP.HCM (4 người)",
  "origin_city": "TP.HCM",
  "destination": "Đà Lạt",
  "start_date": "2027-03-10",
  "end_date": "2027-03-12",
  "budget": 6000000,
  "num_people": 4,
  "travel_style": ["Chill", "Khám phá"],
  "preferences": ["Cà phê", "Thiên nhiên"],
  "notes": "Đi tối thứ 4, về chiều thứ 6",
  "logistics_preferences": {
    "preferred_transport_mode": "BUS",
    "preferred_accommodation_type": "HOMESTAY"
  }
}
```

### Response (`201 Created`, trích các trường chính từ output thực tế)

```json
{
  "trip_id": "8e4790a3-255b-4a3e-9e06-3497cdf0df56",
  "status": "DRAFT",
  "revision": 1,
  "origin_city": "TP.HCM",
  "destination": "Đà Lạt",
  "start_date": "2027-03-10",
  "end_date": "2027-03-12",
  "num_people": 4,
  "transport_only_days": [1],
  "logistics": {
    "origin_city": "TP.HCM",
    "transportation": [
      {
        "transport_id": "auto-outbound-tphcm_dalat_outbound_night",
        "direction": "OUTBOUND",
        "transport_mode": "BUS",
        "provider_name": "Phương Trang (FUTA Bus Lines)",
        "departure_location": "Bến xe Miền Đông Mới",
        "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
        "departure_at": "2027-03-10T23:00:00+07:00",
        "arrival_at": "2027-03-11T06:00:00+07:00",
        "meeting_at": "2027-03-10T22:30:00+07:00",
        "meeting_time_source": "SYSTEM_SUGGESTED",
        "passenger_count": 4,
        "price_min_per_person": 290000.0,
        "price_max_per_person": 350000.0,
        "total_cost": null,
        "total_cost_min": 1160000.0,
        "total_cost_max": 1400000.0,
        "cost_status": "RANGE",
        "booking_status": "NOT_BOOKED",
        "selection_state": "SUGGESTED",
        "verification_status": "UNVERIFIED",
        "lookup_url": "https://futabus.vn/",
        "checked_at": "2026-12-17"
      },
      {
        "transport_id": "auto-return-dalat_tphcm_return_afternoon",
        "direction": "RETURN",
        "transport_mode": "BUS",
        "provider_name": "Phương Trang (FUTA Bus Lines)",
        "departure_at": "2027-03-12T14:00:00+07:00",
        "arrival_at": "2027-03-12T21:00:00+07:00",
        "meeting_at": "2027-03-12T13:30:00+07:00",
        "meeting_time_source": "SYSTEM_SUGGESTED",
        "total_cost": null,
        "total_cost_min": 1160000.0,
        "total_cost_max": 1400000.0,
        "cost_status": "RANGE",
        "booking_status": "NOT_BOOKED",
        "selection_state": "SUGGESTED",
        "verification_status": "UNVERIFIED"
      }
    ],
    "accommodations": [
      {
        "accommodation_id": "auto-stay-homestay_dalat_002",
        "place_id": "homestay_dalat_002",
        "name": "Củi Homestay",
        "accommodation_type": "HOMESTAY",
        "checkin_at": "2027-03-11T14:00:00+07:00",
        "checkout_at": "2027-03-12T12:00:00+07:00",
        "nights": 1,
        "guest_count": 4,
        "room_count": 2,
        "room_count_source": "DERIVED_FROM_CAPACITY",
        "room_capacity": 2,
        "pricing_mode": "PER_ROOM_PER_NIGHT",
        "total_cost": null,
        "total_cost_min": 600000.0,
        "total_cost_max": 1300000.0,
        "cost_status": "RANGE",
        "booking_status": "NOT_BOOKED",
        "selection_state": "SUGGESTED",
        "verification_status": "UNVERIFIED",
        "price_verified": false,
        "availability_verified": false
      }
    ],
    "recommendations": {
      "transport": { "status": "RECOMMENDED", "needs_user_confirmation": true },
      "accommodation": { "status": "RECOMMENDED", "nights": 1, "alternatives": ["...", "..."] }
    }
  },
  "budget_summary": {
    "currency": "VND",
    "total_budget": 6000000.0,
    "transport_min_total": 2320000.0,
    "transport_max_total": 2800000.0,
    "accommodation_min_total": 600000.0,
    "accommodation_max_total": 1300000.0,
    "logistics_min_total": 2920000.0,
    "logistics_max_total": 4100000.0,
    "known_ticket_total": 1100000.0,
    "estimated_min_total": 4020000.0,
    "estimated_max_total": 5200000.0,
    "within_budget_certain": true,
    "budget_status_message": "Chi phí dự kiến ước tính từ 4.020.000đ đến 5.200.000đ, nằm trong ngân sách 6.000.000đ đối với các khoản đã tính."
  },
  "days": [
    { "day_number": 1, "date": "2027-03-10", "day_type": "TRANSPORT_ONLY", "items": [] },
    { "day_number": 2, "date": "2027-03-11", "day_type": "SIGHTSEEING", "items": ["08:30-10:00", "15:30-17:00"] },
    { "day_number": 3, "date": "2027-03-12", "day_type": "SIGHTSEEING", "items": ["08:30-10:00"] }
  ]
}
```

---

## 6. Mapping tích hợp Frontend (PR #39 & màn hình Trip Planner)

| Màn hình / Thành phần Frontend | Field Backend tương ứng | Lưu ý tích hợp |
|---|---|---|
| Form tạo chuyến đi (`CreateTrip`) | `origin_city`, `destination`, `start_date`, `end_date`, `num_people`, `budget`, `accommodation_required`, `logistics_preferences` | Không mặc định `origin_city`; gửi `null` nếu người dùng để trống. |
| Card Phương tiện (Đi / Về) | `logistics.transportation[]` (`provider_name`, `departure_at`, `arrival_at`, `meeting_at`, `meeting_time_source`, `total_cost_min/max`, `cost_status`, `booking_status`, `lookup_url`) | Hiển thị badge *"Chưa đặt vé / Tham khảo"* khi `selection_state == "SUGGESTED"`. Khi `recommendations.transport.status == "MODE_UNAVAILABLE"`, hiển thị `alternatives` để người dùng tự chọn. |
| Card Lưu trú | `logistics.accommodations[]` + `logistics.recommendations.accommodation.alternatives` | Hiển thị `nights`, `room_count` / `unit_count`, khoảng giá `total_cost_min..total_cost_max`, và chú thích *"Chưa xác minh phòng trống"*. |
| Nút xác nhận đã đặt vé / phòng | `PATCH /api/v1/trips/{trip_id}/bookings/{booking_id}` với `booking_status: "CONFIRMED"` và `expected_revision` | Chỉ chủ chuyến đi (`owner`) mới được gọi; thành viên khác nhận `403`. |
| Thanh ngân sách | `budget_summary.estimated_min_total`, `estimated_max_total`, `logistics_min_total`, `logistics_max_total`, `budget_status_message` | Hiển thị khoảng giá khi `has_price_range_costs == true`; không hiển thị số trung bình giả. |
| Checklist chuẩn bị | `checklist[]` (`logi_book_transport_*`, `logi_meeting_*`, `logi_book_stay_*`, `logi_checkin_stay_*`) | Cập nhật qua `PATCH /api/v1/trips/{trip_id}/checklist` có `expected_revision`. |
| AI Assistant | `POST /api/v1/trips/{trip_id}/assistant/chat` | Assistant Context đã có sẵn giờ tập trung, nhà xe, giờ đến, homestay, trạng thái đặt chỗ, khoảng chi phí, và checklist (đã redact PII). |

---

## 7. Bảng mã lỗi nghiệp vụ

| HTTP | Error Code | Khi nào xảy ra |
|---:|---|---|
| `401` | `UNAUTHORIZED` | Thiếu hoặc JWT không hợp lệ. |
| `403` | `FORBIDDEN` | Thành viên không phải chủ chuyến đi cố gọi `PUT /logistics`, `PATCH /bookings/{id}`, hoặc `POST /generate`. |
| `404` | `NOT_FOUND` | Người ngoài truy cập chuyến đi hoặc `booking_id` không tồn tại. |
| `409` | `CONCURRENT_MODIFICATION` | `expected_revision` cũ hơn revision hiện tại trong DB (hoặc chuyến đi thay đổi trong lúc AI đang generate). |
| `409` | `LOGISTICS_SCHEDULE_CONFLICT` / `PROTECTED_STOP_SCHEDULE_CONFLICT` | Đổi giờ di chuyển/lưu trú gây xung đột với lịch trình hiện có hoặc điểm đã check-in/gắn chi phí. |
| `422` | `TRIP_TOO_SHORT` | Thời lượng chuyến đi quá ngắn để hoàn tất tuyến khứ hồi (VD: đi xe đêm TP.HCM → Đà Lạt trong 1 ngày). Hệ thống **không tự kéo dài ngày**. |
| `422` | `LOGISTICS_TIME_CONFLICT` | Giờ phương tiện xung đột với khung giờ nhận/trả phòng tiêu chuẩn (VD: chuyến về `05:00`/`06:00` hoặc đến `23:30` không đủ khung giờ hỗ trợ). Thông báo tiếng Việt rõ ràng, không lộ mã kỹ thuật `logi:*`, và không lưu dữ liệu dang dở vào DB. |
| `422` | `CONFIRMED_BOOKING_TIME_CONFLICT` | Thay đổi giờ di chuyển xung đột với booking đã `CONFIRMED`. Booking đã xác nhận được bảo toàn nguyên vẹn. |
| `422` | `VALIDATION_ERROR` | Truyền thiếu một đầu của khoảng giá (`price_min_per_person` mà thiếu `price_max_per_person`), `min > max`, hoặc giá trị enum không hợp lệ. |
