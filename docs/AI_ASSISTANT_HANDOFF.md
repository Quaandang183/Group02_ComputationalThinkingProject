# AI Assistant Handoff — Authorized Trip Snapshot Contract (BE-04)

> **Đối tượng nhận bàn giao:** Thành viên phụ trách **AI Integration** (`assistant_service.py`)
> **Mục tiêu:** Cung cấp đầy đủ hợp đồng `snapshot` đã được Backend xác thực, phân quyền và làm sạch (BE-04), đồng thời ghi nhận chính xác những intent/lỗi hiện tại của `assistant_service.py` để AI nâng cấp an toàn mà không phải sửa code Backend.

---

## 1. Giao diện gọi `assistant_service.py` từ Backend

Backend gọi trực tiếp hàm hiện có trong `backend/app/modules/planning/assistant_service.py` đúng 1 lần cho mỗi request `POST /api/v1/trips/{trip_id}/assistant/chat`:

```python
result: AssistantAnswer = await answer_trip_question(
    trip_id,          # str (path param đã xác thực)
    user.id,          # str (trích từ JWT, không lấy từ client)
    payload.message,  # str (đã strip, 1..1000 ký tự)
    _load_snapshot,   # async (trip_id, user_id) -> dict[str, Any] | None
    today=today,      # date hiện tại theo múi giờ Asia/Ho_Chi_Minh
)
```

Sau khi nhận `AssistantAnswer`, Backend thực hiện hậu kiểm `validate_assistant_proposals(result.proposals, snapshot, trip_id)`:
- Chỉ giữ các `proposal` có `trip_id` khớp, `notice_id` thuộc danh sách thông báo đang mở của chính user, `item_id` thuộc lịch trình hiện tại, `replacement_place_id` khớp và đã `verified=True`.
- Luôn ép `requires_confirmation = True`. Không tự áp dụng bất kỳ thay đổi nào.

---

## 2. Contract `snapshot` đầy đủ mà Backend đã cung cấp

| Trường top-level | Kiểu | Nguồn | Trạng thái sử dụng trong `assistant_service.py` |
| :--- | :--- | :--- | :--- |
| `trip_id` | `str` | `Trip.id` | Đang dùng (kiểm tra khớp `trip_id`) |
| `revision` | `int` | `Trip.budget_breakdown._revision` | Mới (BE-04 cung cấp sẵn) |
| `destination` | `str \| None` | `Trip.destination_city` | Mới |
| `origin_city` | `str \| None` | BE-02 `_schedule.origin_city` | Mới |
| `start_date` | `str \| None` (`YYYY-MM-DD`) | `Trip.start_date` (VN date) | Đang dùng (`_today_items`) |
| `end_date` | `str \| None` (`YYYY-MM-DD`) | `Trip.end_date` (VN date) | Mới |
| `days` | `list[dict]` | BE-02 schedule + `Itinerary` + `Place` | Đang dùng (`day_number`, `date`, `items`); **chưa dùng** `day_type`, `fixed_events`, `activity_windows` |
| `members` | `list[dict]` | `TripMember` JOIN `User` | Đang dùng (`user_id`, `full_name`, `display_name`) |
| `checkins` | `list[dict]` | `ActivityCheckin` (dedup, không GPS) | Đang dùng (`item_id`, `user_id`) |
| `checklist` | `list[dict]` | `Trip.checklist_items` (lọc mục riêng user khác) | Đang dùng (`label`, `checked`) |
| `bookings` | `list[dict]` | BE-03 `build_assistant_bookings_snapshot()` | Đang dùng (`kind`, `label`, `status`) |
| `notices` | `list[dict]` | `Notification` (chỉ user hiện tại, open, non-stale) | Đang dùng (`notification_id`, `type`, `title`, `message`, `action_payload`) |
| `transportation` | `list[dict]` | BE-03 `_logistics.transportation` (allow-list an toàn) | **Mới — AI chưa đọc** |
| `accommodations` | `list[dict]` | BE-03 `_logistics.accommodations` (allow-list an toàn) | **Mới — AI chưa đọc** |
| `budget_summary` | `dict` | BE-03 `compute_trip_budget_summary()` (Decimal) | **Mới — AI chưa đọc** |
| `current_item_id` | `str \| None` | Request client (đã xác minh thuộc trip) | Đang dùng (check-in) |

### Chi tiết các cấu trúc con mới sẵn sàng cho AI

1. **`days[i]`**:
   - `trip_id`, `day_number`, `date` (`YYYY-MM-DD`), `day_type` (`"TRANSPORT_ONLY" | "MIXED" | "SIGHTSEEING"`),
   - `fixed_events`: `[{event_id, event_type, title, day_number, date, start_time, end_time, start_at, end_at, spans_overnight, is_continuation, continues_next_day, location_name, notes}]`
   - `activity_windows`: `[{start_time, end_time}]`
   - `items`: `[{trip_id, item_id, place_id, place_name, category, start_time, end_time, status, is_indoor}]`
2. **`transportation[i]`** (allow-list an toàn):
   - `direction` (`OUTBOUND | RETURN`), `transport_mode` (`BUS | FLIGHT | TRAIN | PRIVATE_CAR | MOTORBIKE | OTHER | UNDECIDED`), `provider_name`, `meeting_location`, `meeting_at`, `departure_location`, `arrival_location`, `departure_at`, `arrival_at`, `booking_status`, `verification_status`.
3. **`accommodations[i]`** (allow-list an toàn):
   - `name`, `address`, `checkin_at`, `checkout_at`, `room_count`, `booking_status`, `verification_status`.
4. **`budget_summary`**:
   - `total_budget`, `known_estimated_total`, `known_transport_total`, `known_accommodation_total`, `known_ticket_total`, `actual_expenses_total`, `remaining_budget`, `has_unknown_costs`, `unknown_cost_items_count`, `estimate_scope`.

---

## 3. Đánh giá năng lực hiện tại & Các lỗi tồn đọng của `assistant_service.py`

### 3.1 Các intent đã hoạt động tốt
- Lịch trình điểm tham quan hôm nay (`"Hôm nay đi đâu?"`, `"Hôm nay có những hoạt động gì?"` khi có `items`).
- Checklist còn thiếu (`"Checklist còn thiếu gì?"`).
- Check-in nhóm khi truyền `current_item_id` hoặc khi hôm nay có đúng 1 điểm (`"Ai chưa check-in?"`).
- Trạng thái booking đơn lẻ cho `bus` (`"Đặt vé xe chưa?"`), `flight` (`"Vé máy bay đã đặt chưa?"`), `train` (`"Đặt vé tàu chưa?"`), `lodging` với từ khóa `"phòng"`/`"khách sạn"` (`"Đặt phòng chưa?"`).
- Cảnh báo Smart Notice đang mở và xuất `AssistantProposal` khi `verified=True`.
- Chặn một số câu lệnh ghi dữ liệu (`"hãy đặt"`, `"hãy đổi"`, `"check in giúp"`, `"thanh toán giúp"`).

### 3.2 Kết quả kiểm thử thực tế trên 8 câu hỏi trọng điểm (Benchmark cho AI)

Chạy trực tiếp trên `assistant_service.py` hiện tại với snapshot mẫu (có đầy đủ xe khách Phương Trang đi 22:00 tập trung 21:00 ở Bến xe Miền Đông, máy bay về chưa đặt, Homestay Rừng Thông pending, Thác Datanla 08:30, cảnh báo mưa tại Thác Datanla, ngân sách 5.000.000 / còn lại 1.120.000):

| # | Câu hỏi | Kết quả thực tế hiện tại | Trạng thái | Nguyên nhân gốc & Việc AI cần xử lý |
| :-: | :--- | :--- | :---: | :--- |
| 1 | `"Đặt homestay chưa?"` | *"Bạn có thể hỏi lịch hôm nay, checklist, đặt vé/phòng, check-in hoặc cảnh báo của chuyến này."* | **CHƯA HỖ TRỢ** | `_BOOKING_ALIASES["lodging"]` thiếu `"homestay"`, `"resort"`, `"villa"`, `"hostel"`, `"bungalow"`, `"cho o"`. |
| 2 | `"Tập trung lúc nào, ở đâu?"` | *"Bạn có thể hỏi lịch hôm nay, checklist, đặt vé/phòng, check-in hoặc cảnh báo của chuyến này."* | **CHƯA HỖ TRỢ** | Chưa có intent đọc `transportation[*].meeting_at`, `meeting_location` hoặc `days[*].fixed_events` (`MEETING`). |
| 3 | `"Mấy giờ xe chạy?"` | *"TripWise chưa có lịch, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này..."* | **CHƯA HỖ TRỢ** | Từ khóa `"may gio"` bị bắt vào `external_info` trước khi kiểm tra `snapshot["transportation"]` (`departure_at`, `arrival_at`, `verification_status`). Cần trả giờ đã lưu kèm nhãn rõ `verification_status` (chưa xác minh / người dùng tự xác nhận). |
| 4 | `"Ở khách sạn nào?"` | *"Bạn có thể hỏi lịch hôm nay, checklist, đặt vé/phòng, check-in hoặc cảnh báo của chuyến này."* | **CHƯA HỖ TRỢ** | Chưa có intent hỏi thông tin nơi lưu trú (`snapshot["accommodations"]`: `name`, `address`, `checkin_at`, `checkout_at`). |
| 5 | `"Vé xe và phòng đã đặt chưa?"` | *"Vé xe chiều đi: đã xác nhận."* | **THIẾU ĐỐI TƯỢNG** | `_booking_kind()` chỉ trả về loại đầu tiên (`bus`) và bỏ sót `lodging`. Cần hỗ trợ câu hỏi đa đối tượng (multi-entity). |
| 6 | `"Có mưa ở khách sạn không?"` | *"Homestay Rừng Thông: đang chờ xác nhận."* | **LỖI PHÂN LOẠI (BUG)** | **Lỗi bỏ dấu tiếng Việt:** `_normalize("mưa")` thành `"mua"`, trùng từ `"mua"` (buy) trong nhánh `booking` (`_has(text, "dat", "mua", ...)`), kết hợp `"khach san"` -> phân loại nhầm thành hỏi booking thay vì `weather`! Cần kiểm tra dấu tiếng Việt (`\bmưa\b`) hoặc ưu tiên `weather` trước khi khớp `"mua"`. Ngoài ra chưa phân biệt thời tiết tại khách sạn vs điểm tham quan. |
| 7 | `"Còn bao nhiêu tiền?"` | *"TripWise chưa có lịch, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này..."* | **CHƯA HỖ TRỢ** | `"bao nhieu tien"` bị rơi vào `external_info`. Chưa đọc `snapshot["budget_summary"]` (`total_budget`, `known_estimated_total`, `actual_expenses_total`, `remaining_budget`, `has_unknown_costs`). |
| 8 | `"Hôm nay có những hoạt động gì?"` | *"08:30 – Thác Datanla."* | **HỖ TRỢ MỘT PHẦN** | Trả đúng `items` của ngày tham quan; tuy nhiên với ngày `TRANSPORT_ONLY` (khi `items == []` nhưng có `fixed_events` như tập trung / lên xe đêm), hiện trả *"Chưa có hoạt động nào được lưu cho hôm nay."* thay vì liệt kê `fixed_events`. |

### 3.3 Các thiếu sót bổ sung cần lưu ý
- **Trạng thái booking mới từ BE-03:** `assistant_service.py` mới map `confirmed`, `pending`, `cancelled`/`canceled`, `not_booked`; các trạng thái `not_required` ("không cần đặt") và `unknown` ("chưa có thông tin") đang rơi chung vào `"chưa xác minh"`.
- **Phương tiện mở rộng:** BE-03 có thêm `private_car`, `motorbike`, `other`, `undecided` trong `bookings[*].kind`; `_BOOKING_ALIASES` hiện chỉ nhận `flight`, `bus`, `train`, `lodging`.
- **Câu lệnh ghi dữ liệu chưa bắt hết:** Các câu như `"Đặt vé giúp tôi"`, `"Hủy phòng đi"`, `"Xóa chuyến đi"`, `"Đổi lịch ngay"`, `"Đánh dấu tất cả checklist"` chưa khớp danh sách cụm từ trong nhánh `write_request` (hiện Backend đã chặn tuyệt đối không ghi DB ở tầng route, nhưng AI nên mở rộng `write_request` để câu trả lời nhất quán hơn).

---

## 4. Ví dụ Snapshot JSON thực tế để AI tự viết unit test

```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "revision": 1,
  "destination": "Đà Lạt",
  "origin_city": "TP.HCM",
  "start_date": "2027-01-10",
  "end_date": "2027-01-12",
  "days": [
    {
      "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
      "day_number": 1,
      "date": "2027-01-10",
      "day_type": "TRANSPORT_ONLY",
      "fixed_events": [
        {
          "event_id": "logi:meeting:bus-out",
          "event_type": "MEETING",
          "title": "Tập trung khởi hành (Bến xe Miền Đông)",
          "day_number": 1,
          "date": "2027-01-10",
          "start_time": "21:00",
          "end_time": "21:30",
          "start_at": "2027-01-10T21:00:00+07:00",
          "end_at": "2027-01-10T21:30:00+07:00",
          "spans_overnight": false,
          "is_continuation": false,
          "continues_next_day": false,
          "location_name": "Bến xe Miền Đông",
          "notes": ""
        },
        {
          "event_id": "logi:transport:bus-out",
          "event_type": "OUTBOUND_TRANSPORT",
          "title": "Chiều đi (xe khách - Phương Trang)",
          "day_number": 1,
          "date": "2027-01-10",
          "start_time": "22:00",
          "end_time": "24:00",
          "start_at": "2027-01-10T22:00:00+07:00",
          "end_at": "2027-01-11T06:00:00+07:00",
          "spans_overnight": true,
          "is_continuation": false,
          "continues_next_day": true,
          "location_name": "Bến xe Miền Đông",
          "notes": ""
        }
      ],
      "activity_windows": [],
      "items": []
    },
    {
      "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
      "day_number": 2,
      "date": "2027-01-11",
      "day_type": "MIXED",
      "fixed_events": [
        {
          "event_id": "logi:transport:bus-out",
          "event_type": "OUTBOUND_TRANSPORT",
          "title": "Chiều đi (xe khách - Phương Trang)",
          "day_number": 2,
          "date": "2027-01-11",
          "start_time": "00:00",
          "end_time": "06:00",
          "start_at": "2027-01-10T22:00:00+07:00",
          "end_at": "2027-01-11T06:00:00+07:00",
          "spans_overnight": true,
          "is_continuation": true,
          "continues_next_day": false,
          "location_name": "Bến xe Miền Đông",
          "notes": ""
        },
        {
          "event_id": "logi:checkin:stay-1",
          "event_type": "HOTEL_CHECKIN",
          "title": "Nhận phòng tại Homestay Rừng Thông",
          "day_number": 2,
          "date": "2027-01-11",
          "start_time": "14:00",
          "end_time": "14:45",
          "start_at": "2027-01-11T14:00:00+07:00",
          "end_at": "2027-01-11T14:45:00+07:00",
          "spans_overnight": false,
          "is_continuation": false,
          "continues_next_day": false,
          "location_name": "25 Khe Sanh, Đà Lạt",
          "notes": ""
        }
      ],
      "activity_windows": [
        { "start_time": "06:00", "end_time": "14:00" },
        { "start_time": "14:45", "end_time": "24:00" }
      ],
      "items": [
        {
          "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
          "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc",
          "place_id": "pl_thac",
          "place_name": "Thác Datanla",
          "category": "Nature",
          "start_time": "08:30",
          "end_time": "10:30",
          "status": "PENDING",
          "is_indoor": false
        }
      ]
    }
  ],
  "members": [
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "user_id": "537b6caa-7ad1-49bb-80a7-0f995b2fb1ad", "full_name": "Nguyễn Văn An", "display_name": "Nguyễn Văn An", "role": "OWNER" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "user_id": "0ffc9e51-45ca-4efa-9df2-a094ac0896b5", "full_name": "Trần Bình", "display_name": "Trần Bình", "role": "MEMBER" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "user_id": "67ef1198-d1d9-48a9-9abe-a8bf0d15acf3", "full_name": "Lê Chi", "display_name": "Lê Chi", "role": "MEMBER" }
  ],
  "checkins": [
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc", "user_id": "0ffc9e51-45ca-4efa-9df2-a094ac0896b5" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc", "user_id": "537b6caa-7ad1-49bb-80a7-0f995b2fb1ad" }
  ],
  "checklist": [
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "checklist_id": "chk_1", "label": "Mang CMND/CCCD", "checked": true, "category": "Giấy tờ" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "checklist_id": "chk_2", "label": "Đặt vé máy bay chiều về", "checked": false, "category": "Di chuyển" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "checklist_id": "chk_3", "label": "Mang áo ấm", "checked": false, "category": "Trang phục" }
  ],
  "bookings": [
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "kind": "bus", "label": "Vé xe chiều đi", "status": "confirmed" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "kind": "flight", "label": "Vé máy bay chiều về", "status": "not_booked" },
    { "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05", "kind": "lodging", "label": "Homestay Rừng Thông", "status": "pending" }
  ],
  "notices": [
    {
      "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
      "notification_id": "1",
      "type": "WEATHER",
      "title": "Cảnh báo mưa",
      "message": "Dự báo mưa lớn tại Thác Datanla, gợi ý chuyển sang Cà Phê Tùng Trong Nhà.",
      "resolved": false,
      "dismissed": false,
      "action_payload": {
        "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
        "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc",
        "affected_place_id": "pl_thac",
        "trigger": "rain",
        "suggested_place_id": "pl_cafe",
        "verified": true,
        "resolved": false,
        "dismissed": false
      }
    }
  ],
  "transportation": [
    {
      "direction": "OUTBOUND",
      "transport_mode": "BUS",
      "provider_name": "Phương Trang",
      "meeting_location": "Bến xe Miền Đông",
      "meeting_at": "2027-01-10T21:00:00+07:00",
      "departure_location": "Bến xe Miền Đông",
      "arrival_location": "Bến xe Đà Lạt",
      "departure_at": "2027-01-10T22:00:00+07:00",
      "arrival_at": "2027-01-11T06:00:00+07:00",
      "booking_status": "CONFIRMED",
      "verification_status": "USER_CONFIRMED"
    },
    {
      "direction": "RETURN",
      "transport_mode": "FLIGHT",
      "provider_name": "Vietnam Airlines",
      "meeting_location": null,
      "meeting_at": null,
      "departure_location": "Sân bay Liên Khương",
      "arrival_location": "Sân bay Tân Sơn Nhất",
      "departure_at": "2027-01-12T16:00:00+07:00",
      "arrival_at": "2027-01-12T17:00:00+07:00",
      "booking_status": "NOT_BOOKED",
      "verification_status": "UNVERIFIED"
    }
  ],
  "accommodations": [
    {
      "name": "Homestay Rừng Thông",
      "address": "25 Khe Sanh, Đà Lạt",
      "checkin_at": "2027-01-11T14:00:00+07:00",
      "checkout_at": "2027-01-12T12:00:00+07:00",
      "room_count": 2,
      "booking_status": "PENDING",
      "verification_status": "UNVERIFIED"
    }
  ],
  "budget_summary": {
    "total_budget": 5000000.0,
    "known_estimated_total": 3880000.0,
    "known_transport_total": 2400000.0,
    "known_accommodation_total": 1000000.0,
    "known_ticket_total": 480000.0,
    "actual_expenses_total": 0.0,
    "remaining_budget": 1120000.0,
    "has_unknown_costs": false,
    "unknown_cost_items_count": 0,
    "estimate_scope": "known_trip_costs_complete"
  },
  "current_item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc"
}
```

---

## 5. Phạm vi file & Quy tắc bắt buộc cho AI Integration

### File AI được phép chỉnh sửa
- `backend/app/modules/planning/assistant_service.py`
- `backend/tests/test_ai_integration.py` (bổ sung unit test cho các intent mới)

### File Backend AI KHÔNG nên tự ý chỉnh sửa
- `backend/app/api/assistant_routes.py`
- `backend/app/modules/planning/assistant_context.py`
- `backend/app/modules/planning/assistant_schemas.py`
- `backend/app/api/trip_routes.py`, `backend/app/database/*`, `backend/app/core/*`

### Quy tắc Read-Only & Privacy bắt buộc
1. **Giữ nguyên signature** `answer_trip_question(trip_id, user_id, question, load_snapshot, *, today=None) -> AssistantAnswer` và model `AssistantAnswer` / `AssistantProposal`.
2. **Không bao giờ ghi DB, gửi notification, hay gọi external HTTP API** trong `assistant_service.py`.
3. **Không bịa dữ liệu khi field `null` hoặc rỗng:** Phân biệt rõ *chưa đặt* (`not_booked`) vs *chưa có thông tin* (`unknown`) vs *không cần đặt* (`not_required`), và *chưa có dữ liệu thời tiết* vs *0% mưa*.
4. **Không tự khẳng định giá/lịch/chỗ còn là đã xác minh** nếu `verification_status != "VERIFIED"`.
5. **Không yêu cầu bổ sung dữ liệu nhạy cảm** (mã PNR, CCCD, hộ chiếu, SĐT cá nhân, tọa độ GPS check-in, email, ghi chú riêng tư) vào snapshot.
6. Khi trả `budget_summary`, luôn nêu rõ cảnh báo nếu `has_unknown_costs == True` và tách bạch `remaining_budget` (dự toán) với `actual_expenses_total` (chi thực tế).
