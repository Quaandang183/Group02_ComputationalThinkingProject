# BE-03 API CONTRACT — QUẢN LÝ PHƯƠNG TIỆN, LƯU TRÚ & TRẠNG THÁI ĐẶT CHỖ (BÀN GIAO FRONTEND)

- **Phiên bản:** BE-03 (mở rộng tương thích ngược trên nền BE-01, BE-01-R, BE-01.5, BE-02).
- **Múi giờ chuẩn:** `Asia/Ho_Chi_Minh` (`+07:00`). Mọi timestamp đầu vào (`departure_at`, `arrival_at`, `meeting_at`, `checkin_at`, `checkout_at`, `luggage_drop_at`) **bắt buộc có múi giờ**.
- **Giới hạn nghiệp vụ:** Hệ thống quản lý thông tin & gợi ý từ danh mục địa điểm hiện có — **không thanh toán, không gọi API đặt vé/đặt phòng tự động, không khẳng định phòng trống hay giá xác minh từ nhà cung cấp**.

---

## 1. Endpoints & Quyền Truy Cập

| Method | Endpoint | Quyền truy cập | Mục đích |
| :---: | --- | --- | --- |
| `POST` | `/api/v1/trips` & `/api/v1/trips/generate` | User đăng nhập (JWT) | Chấp nhận thêm trường tùy chọn `transportation`, `accommodations`, `accommodation_required`. |
| `GET` | `/api/v1/trips/{trip_id}` | Thành viên / Chủ chuyến (`404` nếu ngoài chuyến) | Bổ sung `logistics`, `bookings`, `assistant_bookings_snapshot` và `budget_summary` tách khoản. |
| `GET` | `/api/v1/trips/{trip_id}/logistics` | Thành viên / Chủ chuyến (`404` nếu ngoài chuyến) | Đọc đầy đủ phương tiện, lưu trú, tối đa 3 gợi ý lưu trú thật cùng thành phố, booking, snapshot chatbot, kiểm tra chặng trung chuyển (`transfer_checks`) và dự toán. Hỗ trợ query `?preferred_accommodation_type=HOMESTAY`. |
| `PUT` | `/api/v1/trips/{trip_id}/logistics` | **Chỉ chủ chuyến đi** (`403` member, `404` outsider) | Cập nhật phương tiện & lưu trú nguyên tử, đồng bộ `logi:*` `fixed_events`, tính lại `activity_windows`, hợp nhất checklist, kiểm tra `expected_revision` (OCC). |
| `PATCH` | `/api/v1/trips/{trip_id}/bookings/{booking_id}` | **Chỉ chủ chuyến đi** (`403` member, `404` outsider) | Cập nhật `booking_status` trên đúng nguồn duy nhất (`transport_id` hoặc `accommodation_id`), đồng bộ `fixed_events` (khi hủy) & checklist, hỗ trợ `expected_revision`. |

---

## 2. Trường Logistics, Trạng Thái Booking & Dữ Liệu Chưa Xác Minh

### A. Phương tiện (`transportation[]`)
- `direction`: `"OUTBOUND" | "RETURN"` (chiều đi & chiều về độc lập — VD: đi `BUS`, về `FLIGHT`).
- `transport_mode`: `"BUS" | "FLIGHT" | "TRAIN" | "PRIVATE_CAR" | "MOTORBIKE" | "OTHER" | "UNDECIDED"`.
- `departure_at`, `arrival_at`, `meeting_at`: ISO-8601 có múi giờ (`meeting_at <= departure_at < arrival_at`, hỗ trợ qua đêm và qua tháng/năm).
- `passenger_count`: số nguyên `>= 1` (mặc định theo `num_people`).
- `price_per_person` / `total_cost`: `null` = chưa rõ giá; `0.0` = miễn phí; nếu chỉ nhập `price_per_person`, Backend tính `total_cost = price_per_person * passenger_count` bằng `Decimal`.
- `schedule_status`: `"CONFIRMED_TIMES"` | `"NEEDS_SCHEDULE_INFO"` (khi thiếu giờ đi/đến — không tự bịa giờ xe) | `"ESTIMATED"`.

### B. Lưu trú (`accommodations[]`)
- `accommodation_type`: `"HOTEL" | "HOMESTAY" | "HOSTEL" | "RESORT" | "VILLA" | "BUNGALOW" | "OTHER"`.
- `place_id`: liên kết tới `Place` đã xác minh trong catalog nếu chọn từ danh mục; `null` nếu người dùng tự nhập (`data_source: "USER_PROVIDED"`, không ghi vào bảng `places` dùng chung).
- `checkin_at < checkout_at` (chỉ tạo `HOTEL_CHECKIN` / `HOTEL_CHECKOUT` / `LUGGAGE_DROP` ngắn, **không chặn toàn bộ thời gian ở**).
- `room_count` (`>= 1`), `guest_count` (`>= 1`), `nights` (tính theo ngày địa phương VN từ `checkin_at`→`checkout_at`), `price_per_room_per_night` (`null` = chưa rõ, `0.0` = miễn phí).
- `total_cost = price_per_room_per_night * room_count * nights` (**không bao giờ nhân thêm `guest_count`**).
- `availability_verified: false`, `price_verified: false`: luôn thể hiện trung thực chưa có API kiểm tra phòng/giá live.

### C. Trạng thái đặt chỗ (`booking_status`) & Lựa chọn (`selection_state`)
- `booking_status`:
  - `UNKNOWN`: chưa có thông tin đặt chỗ.
  - `NOT_BOOKED`: người dùng xác nhận chưa đặt.
  - `PENDING`: đang chờ xác nhận.
  - `CONFIRMED`: đã đặt (khi người dùng xác nhận mà chưa có API hãng, `booking_status_source: "USER_CONFIRMED"`, `verification_status: "USER_CONFIRMED"`).
  - `CANCELLED`: đã hủy (tự mở lại việc đặt lại trong checklist với `checked: false` và giải phóng `logi:*` fixed event).
  - `NOT_REQUIRED`: không cần đặt (VD: xe máy cá nhân, ở nhà người quen).
- `selection_state`: `"SUGGESTED" | "USER_SELECTED" | "USER_CONFIRMED"`. Hệ thống **không bao giờ** tự đổi `SUGGESTED` sang `CONFIRMED`.

---

## 3. Ngân Sách Tách Khoản (`budget_summary`)

| Trường | Ý nghĩa |
| --- | --- |
| `known_ticket_total` | Tổng giá vé tham quan đã biết (không tính trùng homestay lặp nhiều ngày). |
| `known_outbound_transport_total` / `known_return_transport_total` / `known_transport_total` | Chi phí phương tiện chiều đi, chiều về và tổng phương tiện đã biết. |
| `known_accommodation_total` | Chi phí lưu trú đã biết (tính theo phòng × đêm, không nhân theo số người). |
| `known_estimated_total` | `known_ticket_total + known_transport_total + known_accommodation_total + known_other_total` (giữ đồng nhất với `total_estimated`). |
| `actual_expenses_total` | Tổng khoản chi thực tế trong bảng `expenses` — **tách biệt hoàn toàn, không cộng trùng vào dự toán**. |
| `remaining_budget` | `total_budget - known_estimated_total` (trước các khoản chưa rõ giá). |
| `per_person_estimated` | `known_estimated_total / num_people`. |
| `unknown_cost_items_count` & `has_unknown_costs` | Số mục chưa rõ chi phí (`null`, khác với `0` miễn phí). |
| `estimate_scope` | `"known_ticket_costs_only"` (chuyến cũ không logistics) \| `"known_trip_costs_partial"` \| `"known_trip_costs_complete"`. |
| `budget_warnings` | Danh sách cảnh báo tiếng Việt khi dự toán chưa đầy đủ hoặc vượt ngân sách. |

---

## 4. Ví Dụ JSON Thực Tế (Trích Từ Integration Test `test_be03_integration.py`)

### A. `PUT /api/v1/trips/{trip_id}/logistics` — Đi xe khách qua đêm, về máy bay, ở homestay (chưa xác nhận đặt phòng)

```json
{
  "origin_city": "TP.HCM",
  "accommodation_required": true,
  "expected_revision": 1,
  "transportation": [
    {
      "transport_id": "out-bus-1",
      "direction": "OUTBOUND",
      "transport_mode": "BUS",
      "provider_name": "Nhà xe người dùng tự nhập",
      "departure_location": "Bến xe Miền Đông",
      "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
      "arrival_latitude": 11.925,
      "arrival_longitude": 108.445,
      "meeting_location": "Cổng 2 Bến xe Miền Đông",
      "meeting_at": "2027-01-10T21:00:00+07:00",
      "departure_at": "2027-01-10T22:00:00+07:00",
      "arrival_at": "2027-01-11T06:00:00+07:00",
      "passenger_count": 4,
      "price_per_person": 300000,
      "booking_status": "CONFIRMED"
    },
    {
      "transport_id": "ret-flight-1",
      "direction": "RETURN",
      "transport_mode": "FLIGHT",
      "departure_location": "Sân bay Liên Khương",
      "arrival_location": "Sân bay Tân Sơn Nhất",
      "departure_at": "2027-01-12T15:00:00+07:00",
      "arrival_at": "2027-01-12T16:10:00+07:00",
      "passenger_count": 4,
      "price_per_person": 300000,
      "booking_status": "NOT_BOOKED"
    }
  ],
  "accommodations": [
    {
      "accommodation_id": "stay-dl-1",
      "place_id": "h_dl_1",
      "accommodation_type": "HOMESTAY",
      "name": "Nhà Gió Homestay",
      "checkin_at": "2027-01-11T14:00:00+07:00",
      "checkout_at": "2027-01-12T12:00:00+07:00",
      "room_count": 2,
      "guest_count": 4,
      "price_per_room_per_night": 500000,
      "booking_status": "PENDING"
    }
  ]
}
```

### B. `GET /api/v1/trips/{trip_id}/logistics` — Response thực tế (`200 OK`)

```json
{
  "trip_id": "01b8d4cc-0bd0-438e-bb72-9d0deeec4364",
  "revision": 2,
  "origin_city": "TP.HCM",
  "destination": "Đà Lạt",
  "start_date": "2027-01-10",
  "end_date": "2027-01-12",
  "accommodation_required": true,
  "transportation": [
    {
      "transport_id": "out-bus-1",
      "direction": "OUTBOUND",
      "transport_mode": "BUS",
      "provider_name": "Nhà xe người dùng tự nhập",
      "departure_location": "Bến xe Miền Đông",
      "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
      "departure_at": "2027-01-10T22:00:00+07:00",
      "arrival_at": "2027-01-11T06:00:00+07:00",
      "meeting_location": "Cổng 2 Bến xe Miền Đông",
      "meeting_at": "2027-01-10T21:00:00+07:00",
      "passenger_count": 4,
      "price_per_person": 300000.0,
      "total_cost": 1200000.0,
      "currency": "VND",
      "booking_status": "CONFIRMED",
      "booking_status_source": "USER_CONFIRMED",
      "selection_state": "USER_CONFIRMED",
      "data_source": "USER_PROVIDED",
      "verification_status": "USER_CONFIRMED",
      "schedule_status": "CONFIRMED_TIMES"
    },
    {
      "transport_id": "ret-flight-1",
      "direction": "RETURN",
      "transport_mode": "FLIGHT",
      "departure_location": "Sân bay Liên Khương",
      "arrival_location": "Sân bay Tân Sơn Nhất",
      "departure_at": "2027-01-12T15:00:00+07:00",
      "arrival_at": "2027-01-12T16:10:00+07:00",
      "passenger_count": 4,
      "price_per_person": 300000.0,
      "total_cost": 1200000.0,
      "currency": "VND",
      "booking_status": "NOT_BOOKED",
      "booking_status_source": "USER_PROVIDED",
      "selection_state": "USER_SELECTED",
      "data_source": "USER_PROVIDED",
      "verification_status": "UNVERIFIED",
      "schedule_status": "CONFIRMED_TIMES"
    }
  ],
  "accommodations": [
    {
      "accommodation_id": "stay-dl-1",
      "place_id": "h_dl_1",
      "accommodation_type": "HOMESTAY",
      "name": "Nhà Gió Homestay",
      "address": "Phường 11, Đà Lạt",
      "checkin_at": "2027-01-11T14:00:00+07:00",
      "checkout_at": "2027-01-12T12:00:00+07:00",
      "room_count": 2,
      "guest_count": 4,
      "price_per_room_per_night": 500000.0,
      "nights": 1,
      "total_cost": 1000000.0,
      "booking_status": "PENDING",
      "data_source": "CATALOG",
      "verification_status": "UNVERIFIED",
      "availability_verified": false,
      "price_verified": false
    }
  ],
  "accommodation_suggestions": [
    {
      "place_id": "h_dl_1",
      "name": "Nhà Gió Homestay",
      "accommodation_type": "HOMESTAY",
      "rating": 4.9,
      "price_per_room_per_night": null,
      "price_verified": false,
      "availability_verified": false,
      "selection_state": "SUGGESTED",
      "booking_status": "NOT_BOOKED",
      "data_source": "CATALOG",
      "verification_status": "UNVERIFIED",
      "note": "Gợi ý từ danh mục địa điểm đã xác minh; chưa xác minh giá phòng và tình trạng phòng trống."
    }
  ],
  "assistant_bookings_snapshot": {
    "bookings": [
      {"kind": "bus", "label": "Vé xe chiều đi", "status": "confirmed"},
      {"kind": "flight", "label": "Vé máy bay chiều về", "status": "not_booked"},
      {"kind": "lodging", "label": "Nhà Gió Homestay", "status": "pending"}
    ]
  },
  "transfer_checks": [
    {
      "leg": "arrival_to_accommodation",
      "from": "Bến xe Liên tỉnh Đà Lạt",
      "to": "Nhà Gió Homestay",
      "distance_km": 2.4,
      "duration_mins": 8,
      "source": "haversine_estimate",
      "verified": false,
      "warning": "Thời gian di chuyển từ Bến xe Liên tỉnh Đà Lạt đến Nhà Gió Homestay chỉ là ước tính, chưa xác minh qua dịch vụ định tuyến."
    }
  ],
  "budget_summary": {
    "currency": "VND",
    "total_budget": 5000000.0,
    "total_estimated": 3400000.0,
    "known_ticket_total": 0.0,
    "known_outbound_transport_total": 1200000.0,
    "known_return_transport_total": 1200000.0,
    "known_transport_total": 2400000.0,
    "known_accommodation_total": 1000000.0,
    "known_estimated_total": 3400000.0,
    "actual_expenses_total": 0.0,
    "remaining_budget": 1600000.0,
    "per_person_estimated": 850000.0,
    "estimate_scope": "known_trip_costs_complete",
    "has_unknown_costs": false,
    "unknown_cost_items_count": 0,
    "budget_warnings": []
  },
  "transport_only_days": [1]
}
```

### C. `PATCH /api/v1/trips/{trip_id}/bookings/ret-flight-1` — Xác nhận đã đặt vé máy bay chiều về

Request:
```json
{
  "booking_status": "CONFIRMED",
  "expected_revision": 2
}
```

Response (`200 OK`, tự xóa task `logi_book_transport_ret-flight-1` khỏi checklist, giữ task phòng đang `PENDING` và giấy tờ bay):
```json
{
  "trip_id": "01b8d4cc-0bd0-438e-bb72-9d0deeec4364",
  "revision": 3,
  "booking": {
    "booking_id": "ret-flight-1",
    "resource_type": "TRANSPORT",
    "direction": "RETURN",
    "kind": "flight",
    "label": "Vé máy bay chiều về",
    "booking_status": "CONFIRMED",
    "booking_status_source": "USER_CONFIRMED",
    "selection_state": "USER_CONFIRMED",
    "verification_status": "USER_CONFIRMED",
    "data_source": "USER_PROVIDED",
    "total_cost": 1200000.0,
    "currency": "VND"
  },
  "assistant_bookings_snapshot": {
    "bookings": [
      {"kind": "bus", "label": "Vé xe chiều đi", "status": "confirmed"},
      {"kind": "flight", "label": "Vé máy bay chiều về", "status": "confirmed"},
      {"kind": "lodging", "label": "Nhà Gió Homestay", "status": "pending"}
    ]
  },
  "checklist": [
    {"checklist_id": "logi_meeting_out-bus-1", "label": "Xác nhận điểm tập trung chiều đi: Cổng 2 Bến xe Miền Đông", "category": "Di chuyển", "checked": false, "source": "LOGISTICS"},
    {"checklist_id": "logi_book_stay_stay-dl-1", "label": "Đặt phòng tại Nhà Gió Homestay", "category": "Lưu trú", "checked": false, "source": "LOGISTICS"},
    {"checklist_id": "logi_checkin_stay_stay-dl-1", "label": "Xác nhận thời gian nhận phòng tại Nhà Gió Homestay", "category": "Lưu trú", "checked": false, "source": "LOGISTICS"},
    {"checklist_id": "logi_docs_flight", "label": "Kiểm tra CCCD/hộ chiếu và quy định hành lý máy bay", "category": "Giấy tờ", "checked": false, "source": "LOGISTICS"}
  ]
}
```

### D. Ví dụ chuyến chưa đặt phòng / thiếu giá phòng (`price_per_room_per_night: null`)
- Khi `accommodations` chứa homestay với `price_per_room_per_night: null`, `booking_status: "NOT_BOOKED"`:
  - `total_cost` trả `null` (không biến thành `0`).
  - `budget_summary.has_unknown_costs` là `true`, `unknown_cost_items_count >= 1`, `estimate_scope: "known_trip_costs_partial"` kèm `budget_warnings: ["Dự toán chưa đầy đủ: còn 1 mục chưa rõ chi phí (chưa tính vào tổng dự toán)."]`.
  - Checklist tự tạo mục `logi_book_stay_<id>` `"Đặt phòng tại ..."`.

---

## 5. Hướng Dẫn Hiển Thị Frontend & Xử Lý Lỗi

1. **Hiển thị nguồn & xác minh trung thực:**
   - Gắn huy hiệu rõ ràng theo `verification_status` / `booking_status_source`: `"Người dùng tự xác nhận"` (`USER_CONFIRMED`) khác với `"Chưa xác minh"` (`UNVERIFIED`). Không hiển thị chữ "Còn phòng" hoặc "Giá chính thức" khi `availability_verified === false` / `price_verified === false`.
   - Khi `price_per_person === null` hoặc `price_per_room_per_night === null`, hiển thị `"Chưa có giá"` thay vì `"0 đ"`. Chỉ hiển thị `"Miễn phí"` khi giá đúng bằng `0`.
2. **Hiển thị ngân sách:**
   - Tách rõ **Dự toán đã biết** (`known_ticket_total`, `known_transport_total`, `known_accommodation_total`, `known_estimated_total`) và **Chi tiêu thực tế đã ghi nhận** (`actual_expenses_total`). Nếu `has_unknown_costs === true`, hiển thị banner từ `budget_warnings`.
3. **Xử lý mã lỗi:**
   - `422`: Lỗi nhập liệu (`meeting_at > departure_at`, `arrival_at <= departure_at`, `checkout_at <= checkin_at`, thiếu timezone, `passenger_count <= 0`, hoặc cố đặt `CONFIRMED` cho gợi ý AI).
   - `409 CONCURRENT_MODIFICATION`: `expected_revision` cũ — nhắc tải lại dữ liệu chuyến đi.
   - `409 LOGISTICS_SCHEDULE_CONFLICT` / `PROTECTED_STOP_SCHEDULE_CONFLICT`: Giờ xe/nhận phòng mới đụng lịch tham quan hiện có; hiển thị danh sách `detail.affected_items` để người dùng điều chỉnh lịch trình trước khi lưu.
   - `403` / `404`: Ẩn nút chỉnh sửa logistics/booking cho thành viên không phải chủ nhóm (`role !== "OWNER"`).
4. **Snapshot cho Chatbot (`assistant_bookings_snapshot`):**
   - Chỉ gồm `{ "bookings": [{ "kind", "label", "status" }] }` khớp trực tiếp với `assistant_service.py`; tuyệt đối không chứa mã đặt chỗ (PNR), thông tin thanh toán, CCCD, SĐT hay `notes`.
