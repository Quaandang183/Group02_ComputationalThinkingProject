# BE-02 API CONTRACT — LẬP LỊCH TRÌNH THỰC TẾ & NGÀY CHỈ DI CHUYỂN (BÀN GIAO FRONTEND)

- **Phiên bản:** BE-02 (tương thích ngược hoàn toàn với Frontend hiện tại và dữ liệu chuyến đi cũ).
- **Múi giờ chuẩn:** `Asia/Ho_Chi_Minh` (`+07:00`).
- **Quy ước khoảng thời gian:** nửa mở `[start, end)` — hai sự kiện hoặc hoạt động chạm đúng biên (VD: `21:00–21:30` và `21:30–22:00`, hoặc kết thúc `24:00` ngày trước và bắt đầu `00:00` ngày sau) **không bị coi là chồng lấn**.

---

## 1. Các Endpoint Liên Quan

| Method | Endpoint | Ghi chú BE-02 |
| :---: | --- | --- |
| `POST` | `/api/v1/trips` | Nhận thêm các trường lịch trình tùy chọn (`origin_city`, `transport_only_days`, `fixed_events`, `activity_windows`). |
| `POST` | `/api/v1/trips/generate` | Tạo chuyến + sinh lịch nháp có xét `fixed_events`, `transport_only_days`, `activity_windows`. Nếu toàn bộ chuyến chỉ di chuyển, không gọi Gemini và trả đủ ngày với `items: []`. |
| `GET` | `/api/v1/trips/{trip_id}` | Luôn trả đủ toàn bộ số ngày `1..days_count` (kể cả ngày `TRANSPORT_ONLY` có `items: []`). |
| `PUT` | `/api/v1/trips/{trip_id}/schedule` | *(Mới — chỉ chủ chuyến đi)* Cập nhật `origin_city`, `fixed_events`, `transport_only_days`, `activity_windows`; bảo toàn `revision`, `feasibility_warnings`, `budget_summary`. |
| `POST` | `/api/v1/trips/{trip_id}/generate` | Tạo lại lịch nháp theo `fixed_events`/`activity_windows` đã lưu; kiểm tra thay đổi đồng thời cả schedule. |
| `PUT` | `/api/v1/trips/{trip_id}/manual-edit` | Cho phép gửi `items: []` cho ngày `TRANSPORT_ONLY`; từ chối (409/422) nếu thêm điểm vào ngày chỉ di chuyển hoặc vượt khung `activity_windows`. |
| `POST` | `/api/v1/trips/{trip_id}/replan-feedback` | Hỗ trợ đổi điểm trên ngày tham quan mà giữ nguyên ngày `TRANSPORT_ONLY`, `day_number` và `fixed_events`. |
| `POST` | `/api/v1/trips/{trip_id}/apply` | Áp dụng lịch nháp sang `ACTIVE`, hỗ trợ ngày `TRANSPORT_ONLY` và chuyến toàn di chuyển. |
| `POST` | `/api/v1/trips/{trip_id}/notices/refresh` & `/resolve-conflict` | Chỉ đề xuất và chấp nhận phương án thay thế nằm trong `activity_windows` thực tế. |
| `POST` | `/api/v1/trips/{trip_id}/items/{item_id}/checkin` | Check-in trễ không tự dời hoạt động vượt qua `RETURN_TRANSPORT`, `HOTEL_CHECKIN/OUT` hay sự kiện cố định khác; vẫn ghi nhận check-in hợp lệ kèm `warnings`. |

---

## 2. Danh Sách Field Mới (Bắt Buộc & Không Bắt Buộc)

### A. Request (`POST /api/v1/trips`, `POST /api/v1/trips/generate`, `PUT /api/v1/trips/{trip_id}/schedule`)

| Trường | Kiểu | Bắt buộc | Mô tả |
| --- | --- | :---: | --- |
| `origin_city` | `string \| null` | Không | Thành phố khởi hành (VD: `"TP.HCM"`). |
| `transport_only_days` | `int[] \| null` | Không | Danh sách `day_number` (`1..days_count`) chỉ di chuyển; không trùng lặp, không vượt phạm vi. Backend cũng tự suy ra ngày `TRANSPORT_ONLY` khi lịch cố định chiếm kín cả ngày. |
| `fixed_events` | `FixedEventInput[]` | Không (mặc định `[]`) | Các mốc cố định (tối đa 100 phần tử). |
| `activity_windows` | `ActivityWindowInput[] \| null` | Không | Khung giờ rảnh tùy chọn do client gửi (`start_time` `00:00..23:59`, `end_time` `00:01..24:00`). Backend đối chiếu bắt buộc: không được mở rộng vượt lịch cố định và không được bỏ sót ngày tham quan. |

#### Cấu trúc `FixedEventInput`

| Trường | Kiểu | Bắt buộc | Quy tắc |
| --- | --- | :---: | --- |
| `event_id` | `string` (1..64) | Có | Duy nhất trong chuyến đi. |
| `event_type` | `enum` | Có | Một trong 8 giá trị: `MEETING`, `OUTBOUND_TRANSPORT`, `RETURN_TRANSPORT`, `TRANSFER`, `LUGGAGE_DROP`, `HOTEL_CHECKIN`, `HOTEL_CHECKOUT`, `PERSONAL_BLOCK`. |
| `title` | `string` (1..255) | Có | Tiêu đề hiển thị (không tự bịa hãng xe/giá vé). |
| `start_at` | ISO-8601 `datetime` | Có | **Bắt buộc có timezone offset** (VD: `2027-01-10T22:00:00+07:00`). Phải nằm trong phạm vi chuyến đi. |
| `end_at` | ISO-8601 `datetime` | Có | **Bắt buộc có timezone offset**, `start_at < end_at`. Cho phép vượt nửa đêm sang ngày tiếp theo; cho phép chạm biên `00:00` ngày sau (`end_date + 1`). |
| `location_name` | `string \| null` | Không | Tên điểm đón/nhận phòng nếu người dùng nhập. |
| `notes` | `string` | Không | Ghi chú tùy chọn (mặc định `""`). |
| `buffer_before_mins` | `int` (`0..240`) | Không | Buffer chuẩn bị trước sự kiện (mặc định `0`, áp dụng đúng 1 lần). |
| `buffer_after_mins` | `int` (`0..240`) | Không | Buffer sau sự kiện (mặc định `0`, áp dụng đúng 1 lần). |

### B. Response mở rộng (`_trip_detail` — giữ nguyên toàn bộ field cũ của Frontend)

- **Cấp gốc chuyến đi:**
  - `origin_city`: `string | null`
  - `transport_only_days`: `int[]` (luôn là mảng, `[]` với chuyến cũ)
  - `fixed_events`: `FixedEvent[]` (danh sách gốc theo ISO `+07:00`)
  - `activity_windows`: `Array<{ day_number, start_time, end_time }> | null` (`null` với chuyến cũ không có ràng buộc lịch trình)
  - `scheduling_status`: `"SCHEDULED" | "TRANSPORT_ONLY_TRIP" | "DRAFT_EMPTY"`
- **Cấp từng ngày trong `days[]`:**
  - Giữ nguyên: `day_number`, `date`, `theme`, `weather_forecast`, `items`
  - Bổ sung:
    - `day_type`: `"TRANSPORT_ONLY" | "MIXED" | "SIGHTSEEING"`
    - `fixed_events`: danh sách phân đoạn sự kiện cố định thuộc ngày đó (đã tách sự kiện qua đêm với `start_time`, `end_time`, `spans_overnight`, `is_continuation`, `continues_next_day`)
    - `activity_windows`: `Array<{ start_time, end_time }>` các khung giờ được tham quan trong ngày (`[]` nếu là `TRANSPORT_ONLY`)

---

## 3. Ví Dụ Request & Response Thực Tế (Trích Từ Kết Quả Chạy Integration Test)

### A. Request `POST /api/v1/trips/generate` (Chuyến xe đêm 3 ngày: Ngày 1 chỉ di chuyển, Ngày 2 & 3 có cả di chuyển và tham quan)

```json
{
  "origin_city": "TP.HCM",
  "destination": "Đà Lạt",
  "start_date": "2027-01-10",
  "end_date": "2027-01-12",
  "budget": 3000000,
  "num_people": 4,
  "travel_style": ["Văn hóa"],
  "preferences": ["Yên tĩnh"],
  "notes": "Đi xe đêm tối ngày 10",
  "transport_only_days": [1],
  "fixed_events": [
    {
      "event_id": "meeting-01",
      "event_type": "MEETING",
      "title": "Tập trung tại điểm đón",
      "start_at": "2027-01-10T21:00:00+07:00",
      "end_at": "2027-01-10T21:30:00+07:00"
    },
    {
      "event_id": "bus-01",
      "event_type": "OUTBOUND_TRANSPORT",
      "title": "Di chuyển đến Đà Lạt",
      "start_at": "2027-01-10T22:00:00+07:00",
      "end_at": "2027-01-11T06:00:00+07:00"
    },
    {
      "event_id": "checkin-01",
      "event_type": "HOTEL_CHECKIN",
      "title": "Nhận phòng khách sạn",
      "start_at": "2027-01-11T14:00:00+07:00",
      "end_at": "2027-01-11T15:00:00+07:00"
    },
    {
      "event_id": "return-01",
      "event_type": "RETURN_TRANSPORT",
      "title": "Trở về TP.HCM",
      "start_at": "2027-01-12T15:00:00+07:00",
      "end_at": "2027-01-12T22:00:00+07:00"
    }
  ]
}
```

### B. Response `201 Created` (Trích nguyên mẫu từ integration test `test_s02_s16_s18`)

```json
{
  "trip_id": "73fc87f6-541e-4e88-9b03-fc086faa58ad",
  "id": "73fc87f6-541e-4e88-9b03-fc086faa58ad",
  "status": "DRAFT",
  "title": "Khám phá Đà Lạt",
  "destination": "Đà Lạt",
  "start_date": "2027-01-10",
  "end_date": "2027-01-12",
  "num_people": 4,
  "member_count": 1,
  "days_count": 3,
  "total_budget": 3000000.0,
  "total_estimated": 480000.0,
  "revision": 1,
  "origin_city": "TP.HCM",
  "transport_only_days": [1],
  "fixed_events": [
    {
      "event_id": "meeting-01",
      "event_type": "MEETING",
      "title": "Tập trung tại điểm đón",
      "start_at": "2027-01-10T21:00:00+07:00",
      "end_at": "2027-01-10T21:30:00+07:00",
      "location_name": null,
      "notes": "",
      "buffer_before_mins": 0,
      "buffer_after_mins": 0
    },
    {
      "event_id": "bus-01",
      "event_type": "OUTBOUND_TRANSPORT",
      "title": "Di chuyển đến Đà Lạt",
      "start_at": "2027-01-10T22:00:00+07:00",
      "end_at": "2027-01-11T06:00:00+07:00",
      "location_name": null,
      "notes": "",
      "buffer_before_mins": 0,
      "buffer_after_mins": 0
    },
    {
      "event_id": "checkin-01",
      "event_type": "HOTEL_CHECKIN",
      "title": "Nhận phòng khách sạn",
      "start_at": "2027-01-11T14:00:00+07:00",
      "end_at": "2027-01-11T15:00:00+07:00",
      "location_name": null,
      "notes": "",
      "buffer_before_mins": 0,
      "buffer_after_mins": 0
    },
    {
      "event_id": "return-01",
      "event_type": "RETURN_TRANSPORT",
      "title": "Trở về TP.HCM",
      "start_at": "2027-01-12T15:00:00+07:00",
      "end_at": "2027-01-12T22:00:00+07:00",
      "location_name": null,
      "notes": "",
      "buffer_before_mins": 0,
      "buffer_after_mins": 0
    }
  ],
  "activity_windows": [
    {"day_number": 2, "start_time": "06:00", "end_time": "14:00"},
    {"day_number": 2, "start_time": "15:00", "end_time": "24:00"},
    {"day_number": 3, "start_time": "00:00", "end_time": "15:00"}
  ],
  "scheduling_status": "SCHEDULED",
  "days": [
    {
      "day_number": 1,
      "date": "2027-01-10",
      "theme": "Ngày 1",
      "day_type": "TRANSPORT_ONLY",
      "fixed_events": [
        {
          "event_id": "meeting-01",
          "event_type": "MEETING",
          "title": "Tập trung tại điểm đón",
          "day_number": 1,
          "date": "2027-01-10",
          "start_time": "21:00",
          "end_time": "21:30",
          "start_at": "2027-01-10T21:00:00+07:00",
          "end_at": "2027-01-10T21:30:00+07:00",
          "spans_overnight": false,
          "is_continuation": false,
          "continues_next_day": false,
          "location_name": null,
          "notes": ""
        },
        {
          "event_id": "bus-01",
          "event_type": "OUTBOUND_TRANSPORT",
          "title": "Di chuyển đến Đà Lạt",
          "day_number": 1,
          "date": "2027-01-10",
          "start_time": "22:00",
          "end_time": "24:00",
          "start_at": "2027-01-10T22:00:00+07:00",
          "end_at": "2027-01-11T06:00:00+07:00",
          "spans_overnight": true,
          "is_continuation": false,
          "continues_next_day": true,
          "location_name": null,
          "notes": ""
        }
      ],
      "activity_windows": [],
      "weather_forecast": null,
      "items": []
    },
    {
      "day_number": 2,
      "date": "2027-01-11",
      "theme": "Ngày 2",
      "day_type": "MIXED",
      "fixed_events": [
        {
          "event_id": "bus-01",
          "event_type": "OUTBOUND_TRANSPORT",
          "title": "Di chuyển đến Đà Lạt",
          "day_number": 2,
          "date": "2027-01-11",
          "start_time": "00:00",
          "end_time": "06:00",
          "start_at": "2027-01-10T22:00:00+07:00",
          "end_at": "2027-01-11T06:00:00+07:00",
          "spans_overnight": true,
          "is_continuation": true,
          "continues_next_day": false,
          "location_name": null,
          "notes": ""
        },
        {
          "event_id": "checkin-01",
          "event_type": "HOTEL_CHECKIN",
          "title": "Nhận phòng khách sạn",
          "day_number": 2,
          "date": "2027-01-11",
          "start_time": "14:00",
          "end_time": "15:00",
          "start_at": "2027-01-11T14:00:00+07:00",
          "end_at": "2027-01-11T15:00:00+07:00",
          "spans_overnight": false,
          "is_continuation": false,
          "continues_next_day": false,
          "location_name": null,
          "notes": ""
        }
      ],
      "activity_windows": [
        {"start_time": "06:00", "end_time": "14:00"},
        {"start_time": "15:00", "end_time": "24:00"}
      ],
      "weather_forecast": {
        "date": "2027-01-11",
        "available": true,
        "rain_probability_percent": 15.0,
        "min_temperature_c": 15.0,
        "max_temperature_c": 23.0,
        "temp_min_c": 15.0,
        "temp_max_c": 23.0,
        "summary": "nắng nhẹ",
        "condition": "nắng nhẹ"
      },
      "items": [
        {
          "item_id": "ffec2dff-6ffb-4b0c-a82a-6a353473d480",
          "place_id": "p1",
          "place_name": "Bảo tàng Lâm Đồng",
          "category": "culture",
          "start_time": "08:00",
          "end_time": "09:30",
          "status": "PENDING",
          "estimated_cost": 160000.0,
          "ai_reason": "Khởi đầu sáng ngày 2."
        },
        {
          "item_id": "854b44a7-c15e-44d4-af40-4dd4b9544ae1",
          "place_id": "p2",
          "place_name": "Vườn hoa Đà Lạt",
          "category": "nature",
          "start_time": "16:00",
          "end_time": "17:30",
          "status": "PENDING",
          "estimated_cost": 200000.0,
          "ai_reason": "Tham quan chiều sau nhận phòng."
        }
      ]
    },
    {
      "day_number": 3,
      "date": "2027-01-12",
      "theme": "Ngày 3",
      "day_type": "MIXED",
      "fixed_events": [
        {
          "event_id": "return-01",
          "event_type": "RETURN_TRANSPORT",
          "title": "Trở về TP.HCM",
          "day_number": 3,
          "date": "2027-01-12",
          "start_time": "15:00",
          "end_time": "22:00",
          "start_at": "2027-01-12T15:00:00+07:00",
          "end_at": "2027-01-12T22:00:00+07:00",
          "spans_overnight": false,
          "is_continuation": false,
          "continues_next_day": false,
          "location_name": null,
          "notes": ""
        }
      ],
      "activity_windows": [
        {"start_time": "00:00", "end_time": "15:00"}
      ],
      "weather_forecast": {
        "date": "2027-01-12",
        "available": true,
        "rain_probability_percent": 15.0,
        "min_temperature_c": 15.0,
        "max_temperature_c": 23.0,
        "temp_min_c": 15.0,
        "temp_max_c": 23.0,
        "summary": "nắng nhẹ",
        "condition": "nắng nhẹ"
      },
      "items": [
        {
          "item_id": "cb64bbb5-4890-47ce-b498-dcee1beb2eba",
          "place_id": "p3",
          "place_name": "Nhà triển lãm Nghệ thuật",
          "category": "culture",
          "start_time": "09:00",
          "end_time": "10:30",
          "status": "PENDING",
          "estimated_cost": 120000.0,
          "ai_reason": "Tham quan trước giờ về."
        }
      ]
    }
  ]
}
```

---

## 4. Hướng Dẫn Hiển Thị `fixed_events` và `items` Theo Trục Thời Gian

1. **Hợp nhất timeline trong từng ngày (`day.fixed_events` + `day.items`):**
   - Gắn nhãn phân biệt `kind: "FIXED"` cho phần tử từ `day.fixed_events` và `kind: "ACTIVITY"` cho phần tử từ `day.items`, sau đó sắp xếp theo `(start_time, end_time)`.
   - Sự kiện cố định (`FIXED`) hiển thị dạng thẻ khóa (không có nút xóa/kéo đổi giờ tham quan hay nút check-in GPS).
2. **Hiển thị chuyến xe đêm (`spans_overnight === true`):**
   - Ngày khởi hành (`continues_next_day === true`): hiển thị nhãn `22:00 – 24:00 (Tiếp tục sang ngày hôm sau)`.
   - Ngày đến (`is_continuation === true`): hiển thị nhãn `00:00 – 06:00 (Tiếp nối từ đêm hôm trước)`.
3. **Hiển thị ngày `TRANSPORT_ONLY`:**
   - Khi `day.day_type === "TRANSPORT_ONLY"` và `day.items.length === 0`: hiển thị banner "Ngày di chuyển cố định" kèm các thẻ `day.fixed_events`, **không hiển thị lỗi "Lịch trống"** và không hiển thị nhiệt độ giả khi `day.weather_forecast === null`.
4. **Hiển thị ngày `MIXED` (có cả di chuyển và tham quan):**
   - Hiển thị xen kẽ `fixed_events` và `items` theo giờ; các nút thêm/sửa thủ công nên gợi ý khung giờ dựa theo `day.activity_windows`.

---

## 5. Mã Lỗi Frontend Cần Xử Lý

| HTTP Status | Trường hợp | Cách Frontend nên xử lý |
| :---: | --- | --- |
| `422` | `fixed_events` chồng lấn, thiếu timezone, ngoài ngày chuyến đi; `transport_only_days` trùng/vượt phạm vi; `activity_windows` thiếu ngày tham quan hoặc mở rộng quá lịch cố định; gửi `items` không rỗng vào ngày `TRANSPORT_ONLY`. | Hiển thị thông báo lỗi tiếng Việt từ `error.message` / `detail` ngay tại form cấu hình lịch trình. |
| `409` (`CONCURRENT_MODIFICATION`) | Lịch trình hoặc `fixed_events` vừa thay đổi đồng thời bởi thao tác khác trong lúc tạo/áp dụng/chỉnh sửa. | Nhắc người dùng tải lại chi tiết chuyến đi (`GET /api/v1/trips/{trip_id}`) trước khi thử lại. |
| `409` | `manual-edit` hoặc `resolve-conflict` vi phạm khung `activity_windows`, đụng giờ nhận phòng / giờ xe về; hoặc cập nhật `schedule` đụng điểm đã check-in/có chi phí. | Hiển thị danh sách lý do cụ thể trong `detail.issues` (hoặc `error.message`). |
| `403` / `404` | Thành viên không phải chủ nhóm sửa `schedule` (`403`) hoặc người ngoài truy cập chuyến đi (`404`). | Ẩn nút chỉnh sửa lịch cố định với `role !== "OWNER"`; điều hướng về trang chủ nếu `404`. |
| `502` / `503` | Gemini trả output sai cấu trúc/vi phạm khung giờ (`502`) hoặc timeout (`503`). | Giữ nguyên trạng thái UI hiện tại (DB không bị mất dữ liệu) và cho phép người dùng bấm thử lại. |

---

## 6. Quy Tắc Timezone & Tương Thích Dữ Liệu Cũ

- Mọi `start_at`/`end_at` gửi lên **bắt buộc có múi giờ** (khuyến nghị `+07:00`). Backend quy đổi toàn bộ sang `Asia/Ho_Chi_Minh` và không phụ thuộc múi giờ máy chủ.
- Các chuyến đi đã tạo trước BE-02 (chưa có `_schedule` trong metadata):
  - `GET /api/v1/trips/{trip_id}` đọc bình thường không cần migration dữ liệu lịch sử.
  - Trả `origin_city: null`, `transport_only_days: []`, `fixed_events: []`, `activity_windows: null`, và mỗi ngày có `day_type: "SIGHTSEEING"`, `fixed_events: []`, `activity_windows: []`.
  - Caller cũ gửi `POST /api/v1/trips` hoặc `POST /api/v1/trips/generate` không kèm các trường mới tiếp tục hoạt động y như trước.
