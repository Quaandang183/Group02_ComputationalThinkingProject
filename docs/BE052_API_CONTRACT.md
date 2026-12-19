# TripWise Backend — BE05.2 API Contract (Planning Data Integration & Real-world Feasibility)

**Phiên bản:** BE05.2 (Bổ sung tương thích ngược trên nền BE01–BE05.1 và BE04.5-R)
**Branch:** `Backend`
**Phạm vi:** Tích hợp dữ liệu thực tế từ catalog BE05.1 (`opening_schedule`, `opening_hours_raw`, `price_metadata`, `weather_suitability`, `is_indoor` nullable, `source_type`, `verified_at`, `verification_status`) vào lập kế hoạch, kiểm tra khả thi, tính chi phí, Smart Notice, Replanning và Assistant Context.

---

## 1. Nguyên tắc tương thích ngược

- Không thay đổi URL, HTTP method hoặc phá vỡ bất kỳ trường response hiện có nào của BE01–BE05.1 và BE04.5.
- Mọi trường dữ liệu mới đều ở dạng **optional additive fields**.
- Không thêm migration database mới (tái sử dụng toàn bộ schema BE05.1 và BE04.5).
- Không tự động thay đổi `total_budget`, không ghi đè giá thủ công/giá booking đã xác nhận, không cộng settlement vào `total_expenses` hoặc `known_estimated_total`.
- Bảo toàn giá trị `Itinerary.estimated_cost = None` (BE01R) cho các khoản chưa rõ giá, giá theo khoảng (`range`), giá cận dưới (`lower_bound`) và giá lưu trú theo phòng/nguyên căn.

---

## 2. Place Public & Trip Item Metadata (Additive Optional Fields)

Áp dụng cho:
- `GET /api/v1/trips/{trip_id}` (`days[].items[]`)
- `POST /api/v1/trips/{trip_id}/generate`, `PUT /api/v1/trips/{trip_id}/manual-edit`, `POST /api/v1/trips/{trip_id}/replan-feedback`, `POST /api/v1/trips/{trip_id}/apply`, `POST /api/v1/trips/{trip_id}/resolve-conflict`
- `GET /api/v1/culture/explore`
- `GET /api/v1/notifications` (`conflict_payload.suggested_place`)

Các trường bổ sung trên mỗi đối tượng địa điểm / mục lịch trình:

| Trường | Kiểu | Mô tả |
|---|---|---|
| `has_gps` | `bool` | `true` khi có cặp `(latitude, longitude)` hợp lệ, hữu hạn, khác `(0, 0)`. |
| `opening_hours_raw` | `string \| null` | Chuỗi giờ mở cửa gốc từ catalog (chỉ đọc, không suy diễn). |
| `opening_schedule_summary` | `object` | Tóm tắt lịch mở cửa (`status`: `OPEN` \| `CLOSED` \| `UNKNOWN`, `source`, `day_code`, `visit_date`, `is_24h`, `shifts`, `display`). |
| `opening_hours_today` | `object` | (Trên `days[].items[]`) Tóm tắt giờ mở cửa cho đúng ngày thực tế của `day_number` theo múi giờ `Asia/Ho_Chi_Minh`. |
| `weather_suitability` | `string \| null` | `"Trong nhà"`, `"Ngoài trời"`, `"Cả hai"`, hoặc `null` (chưa xác định). |
| `is_indoor` | `bool \| null` | `true` (Trong nhà / Cả hai), `false` (Ngoài trời), `null` (chưa xác định — không bao giờ bị coi là `false`). |
| `cost_estimate` | `object` | Chi tiết chi phí theo `place_cost_service` (tính bằng `Decimal`): `pricing_model`, `unit`, `operator`, `known_exact`, `min_total`, `max_total`, `unit_price_min`, `unit_price_max`, `rooms_needed`, `units_needed`, `nights`, `is_estimated`, `is_unknown`, `is_free`, `is_range`, `is_lower_bound`, `is_lodging_rate`, `insufficient_data_reason`, `warnings`, `summary`. |
| `verification_status` | `string \| null` | Trạng thái xác minh hiện tại của địa điểm trong catalog (`verified`, `needs_review`, `excluded_non_dalat`, ...). |

---

## 3. Quy tắc kiểm tra giờ mở cửa theo ngày thực tế

Áp dụng thống nhất trên: Generate, Manual Edit, Feasibility Check, Regenerate, Apply, Delayed Check-in, Smart Notice và Replanning.

### Thứ tự ưu tiên nguồn dữ liệu
1. `opening_schedule` hợp lệ từ BE05.1 (`weekly_variable`, `weekly_uniform`, `open_24h`, `daily_single_shift`, `daily_multi_shift`).
2. `open_time` / `close_time` legacy **chỉ khi** `opening_schedule` không có lịch hoạt động khả dụng và không phải `checkin_checkout_only` / `temporary_status_only`.
3. `UNKNOWN` khi thiếu dữ liệu hoặc sai định dạng (không tự bịa giờ đóng cửa, không tự động loại bỏ địa điểm chỉ vì thiếu metadata).

### Luật xử lý bắt buộc
- Ngày thực tế được tính theo `trip.start_date + (day_number - 1)` theo múi giờ `Asia/Ho_Chi_Minh`.
- Nếu `opening_schedule` ghi rõ ngày đó `CLOSED` hoặc bỏ trống thứ đó trong lịch tuần: **không fallback** sang `open_time`/`close_time`.
- Kiểm tra toàn bộ thời lượng `[start_time, end_time]`:
  - `end_time == close_time` hợp lệ; vượt `close_time` không hợp lệ.
  - Không được đi xuyên qua khoảng nghỉ giữa hai ca (multi-shift).
  - Hỗ trợ ca qua đêm (ví dụ `18:00–02:00`, kể cả phần kéo dài sang rạng sáng ngày hôm sau `00:00–02:00`).
- Khi chỉnh sửa thủ công hoặc apply vi phạm giờ mở cửa đã biết: trả `409 Conflict` kèm `issues` tiếng Việt cụ thể và gợi ý khung giờ khác cùng ngày trong `warnings` (nếu có).

---

## 4. Quy tắc tính chi phí & Budget Summary

Tất cả phép toán tiền tệ thực hiện bằng `Decimal` (làm tròn `ROUND_HALF_UP` đến `0.01`).

| `pricing_model` | Công thức | `Itinerary.estimated_cost` |
|---|---|---|
| `ticket` | `unit_price × party_size` | Giá trị `Decimal` chính xác |
| `estimated_per_person` | `unit_price × party_size` (`is_estimated=true`) | Giá trị `Decimal` chính xác (nếu `operator="="`), `null` nếu `range` |
| `per_room_per_night` | `ceil(party_size / room_capacity) × nights × unit_price` (hoặc `room_count` người dùng chọn); thiếu sức chứa và thiếu `room_count` → `insufficient_data_reason` (không tự mặc định 1 phòng) | `null` trên stop lịch trình (tính một lần trong `logistics.accommodations`) |
| `per_whole_unit_per_night` | `unit_count × nights × unit_price` (không nhân `party_size`, cảnh báo nếu vượt sức chứa) | `null` trên stop lịch trình (tính một lần trong `logistics.accommodations`) |
| `per_glass` / `per_item` | Chỉ nhân theo `quantity` khi có số lượng cụ thể; nếu thiếu `quantity` thì giữ `unit_price_min`/`unit_price_max` tham khảo (`insufficient_data_reason="missing_quantity"`), **không** tự nhân `party_size` | `null` |
| `unknown_unit` | Có giá/khoảng giá tham khảo nhưng chưa rõ đơn vị tính (`unit="unknown"`); giữ `unit_price_min`/`unit_price_max` và `reference_text`, **không** tự gán thành `ticket` và **không** nhân `party_size` | `null` |
| `range` | Giữ `min_total` và `max_total`, không biến `min` thành giá chính xác, **không** đếm nhầm vào `unknown_cost_items_count` | `null` |
| `lower_bound` | Giữ `operator` (`">"` hoặc `">="`), `min_total`, `max_total=null`; phân biệt rõ `>` (chắc chắn vượt khi `min == budget`) và `>=` (trường hợp biên bằng ngân sách) | `null` |
| `free` | `Decimal("0.00")` | `0.0` |
| `unknown` | Không suy diễn thành `0` | `null` |
| `confirmed_booking` / `manual_override` | Bảo toàn nguyên giá đã xác nhận / người dùng nhập kể cả khi đổi `party_size` | Giá trị đã lưu |

### Cập nhật BE05.2-R cho `AccommodationInput` & `logistics.accommodations[]`

- `room_count`: đổi sang `int | None = None` (không còn tự mặc định `1` khi thiếu).
- Các trường optional mới trên request & response:
  - `room_capacity: int | None` (1..50): sức chứa mỗi phòng/căn; dùng để suy ra `room_count = ceil(guest_count / room_capacity)` khi không nhập `room_count`, hoặc kiểm tra cảnh báo thiếu sức chứa khi đã nhập `room_count`.
  - `pricing_mode: "PER_ROOM_PER_NIGHT" | "PER_WHOLE_UNIT_PER_NIGHT"`
  - `unit_count: int | None` (1..20), `price_per_unit_per_night`, `price_min_per_night`, `price_max_per_night`
- Response bổ sung: `room_count_source` (`"USER_PROVIDED"` \| `"DERIVED_FROM_CAPACITY"` \| `"DEFAULT_SINGLE_UNIT"` \| `"UNKNOWN"`), `total_cost_min`, `total_cost_max`, `cost_status` (`"CONFIRMED_MANUAL"` \| `"EXACT"` \| `"RANGE"` \| `"LOWER_BOUND"` \| `"INSUFFICIENT_DATA"` \| `"UNKNOWN"`), `lower_bound_operator` (`">"` \| `">="` \| `null`), `cost_warnings: list[str]`.
- Thứ tự ưu tiên nguồn giá lưu trú (`BE05.2-R2`):
  1. `total_cost` do người dùng nhập / xác nhận (`CONFIRMED_MANUAL`).
  2. Đơn giá chính xác do người dùng cung cấp (`price_per_room_per_night` / `price_per_unit_per_night`).
  3. Khoảng giá do người dùng cung cấp (`price_min_per_night` & `price_max_per_night` — bắt buộc đủ cả hai; chỉ truyền một đầu sẽ trả HTTP `422`).
  4. Metadata giá phù hợp từ `catalog_place.price_metadata` thông qua `estimate_place_cost()` (hỗ trợ cả `per_room_per_night` lẫn `per_whole_unit_per_night`, giữ `price_verified=false`, `availability_verified=false`, không đổi `booking_status`).
  5. Chưa đủ dữ liệu (`room_count` và `room_capacity` cùng thiếu hoặc thiếu `nights`) → `INSUFFICIENT_DATA` kèm cảnh báo.
- Khi thiếu cả `room_count` lẫn `room_capacity` (với `PER_ROOM_PER_NIGHT` và chưa có `total_cost` thủ công): trả `room_count = null`, `total_cost = null`, `cost_status = "INSUFFICIENT_DATA"` kèm cảnh báo kể cả khi đơn giá nằm trong catalog.

### Các trường bổ sung trong `budget_summary`
Áp dụng cho `GET /api/v1/trips/{trip_id}`, `GET /api/v1/trips/{trip_id}/logistics`, `PATCH /api/v1/trips/{trip_id}/bookings/{booking_id}`, `Assistant Context`:

| Trường | Kiểu | Mô tả |
|---|---|---|
| `estimated_min_total` | `float` | Tổng dự kiến tối thiểu (chính xác + cận dưới của khoản `range`/`lower_bound`). |
| `estimated_max_total` | `float \| null` | Tổng dự kiến tối đa; **chỉ** là `null` khi có khoản `unknown` hoặc `lower_bound` (khoản `range` có chặn trên hợp lệ vẫn tính được `estimated_max_total`). |
| `range_cost_items_count` | `int` | Số khoản có khoảng giá bị chặn hai đầu (không đếm vào `unknown_cost_items_count`). |
| `lower_bound_cost_items_count` | `int` | Số khoản giá cận dưới (`>` / `>=`, không đếm vào `unknown_cost_items_count`). |
| `has_lower_bound_costs` | `bool` | Có khoản giá cận dưới (`>` / `>=`) hay không. |
| `has_price_range_costs` | `bool` | Có khoản giá theo khoảng (`range`) hay không. |
| `within_budget_certain` | `bool \| null` | `true` khi mọi khoản đã có chặn trên hợp lệ (`unknown == 0`, không có `lower_bound`) và `estimated_max_total <= total_budget`; `false` khi `estimated_min_total > total_budget` (hoặc `==` với toán tử `>`); `null` khi `min <= budget < max`, có khoản `unknown` hoặc `>=` bằng ngân sách. |
| `budget_status_message` | `string` | Thông điệp tiếng Việt trung thực dựa trên `estimated_min_total` / `estimated_max_total` (không bao giờ hiển thị `0đ vượt ngân sách` khi nguyên nhân là chi phí tối thiểu của khoảng giá/cận dưới). |

---

## 5. Smart Notice & Conflict Resolution

### `POST /api/v1/trips/{trip_id}/notices/refresh`
- **Mưa (`rain_probability_percent >= 70`)**:
  - `is_indoor is False`: cảnh báo điểm ngoài trời.
  - `is_indoor is None`: cảnh báo chưa xác định không gian trong nhà/ngoài trời (không gán nhãn sai là điểm ngoài trời).
  - Ứng viên thay thế bắt buộc: `verification_status == "verified"`, `is_indoor is True`, mở cửa trong đúng khung giờ & ngày thực tế của chuyến đi, và có cặp GPS hợp lệ (`has_gps == true`).
- **Đóng cửa theo lịch tuần (`closure`)**:
  - Tự động phát hiện khi mục lịch trình `PENDING` rơi vào ngày/khung giờ địa điểm đóng cửa theo `opening_schedule`, đề xuất ứng viên thay thế hợp lệ nếu có.
- Không tự sửa lịch trình khi người dùng chưa xác nhận.

### `POST /api/v1/trips/{trip_id}/resolve-conflict`
Request bổ sung trường optional:

```json
{
  "notification_id": 12,
  "item_id": "item-uuid",
  "accept_alternative": true,
  "expected_revision": 3
}
```

- Nếu `expected_revision` khác revision hiện tại hoặc lịch trình đã thay đổi: trả `409 Conflict` (`code: "CONCURRENT_MODIFICATION"`).
- Nếu điểm đã check-in hoặc kết thúc: trả `409 Conflict`.
- Kiểm tra lại `verification_status == "verified"`, `has_gps == true`, điều kiện `is_indoor is True` (với mưa), và giờ mở cửa theo ngày thực tế trước khi commit.
- Bảo toàn nguyên vẹn `_logistics`, booking đã xác nhận, custom checklist và `_finance_revision`.

---

## 6. Assistant Context (Allowlist BE05.2 + Privacy BE04.5-R)

Trong `build_authorized_trip_snapshot()` / `POST /api/v1/trips/{trip_id}/assistant/chat`:
- Mỗi mục trong `days[].items[]` bổ sung các trường chọn lọc an toàn:
  - `weather_suitability`, `has_gps`
  - `opening_status` (`OPEN` \| `CLOSED` \| `UNKNOWN`), `opening_hours_today`, `opening_fits_slot`, `opening_warning`
  - `pricing_model`, `cost_unit`, `is_unknown_cost`, `cost_summary`
- `budget_summary` bổ sung: `budget_status_message`, `within_budget_certain`, `estimated_min_total`, `estimated_max_total`, `has_lower_bound_costs`, `has_price_range_costs`.
- **Không** đưa toàn bộ `price_metadata`, `opening_schedule` thô hoặc `raw_data` vào context.
- Bảo toàn toàn bộ lớp lọc key nhạy cảm và redact PII (`_sanitize_nested`, `_redact_free_text`) của BE04.5-R.
