# TripWise Backend API Contract — BE06.1: Selective AI Assistant Integration

> **Version:** BE06.1 (backward-compatible extension over BE04, BE04.5, BE05.2, BE05.3)
> **Endpoint:** `POST /api/v1/trips/{trip_id}/assistant/chat`
> **Access Control:** JWT required (`Authorization: Bearer <token>`), trip owner or joined member only (`404` for outsiders), rate-limited (`30/minute`).
> **Mode:** Strictly Read-Only (zero DB writes, zero revision/finance_revision mutation, zero automatic bookings or schedule edits).

---

## 1. Request & Response Schema (Không thay đổi breaking)

### Request (`AssistantChatRequest`, `extra="forbid"`)

| Field | Type | Required | Ràng buộc |
|---|---|---:|---|
| `message` | `string` | Có | 1..1000 ký tự sau `.strip()`. Hỗ trợ tiếng Việt có dấu và không dấu. |
| `current_item_id` | `string \| null` | Không | Tối đa 64 ký tự; phải thuộc `trip_id` hiện tại (sai trả `422 INVALID_CURRENT_ITEM`). |

> Client **không được** gửi `user_id`, `role`, `snapshot`, hoặc `system_prompt` (`422 VALIDATION_ERROR`).

### Response (`AssistantChatResponse`, `200 OK`)

| Field | Type | Mô tả |
|---|---|---|
| `trip_id` | `string` | ID chuyến đi đã được phân quyền. |
| `answer` | `string` | Câu trả lời tiếng Việt dựa hoàn toàn trên authorized snapshot hiện tại. |
| `reminders` | `list[string]` | Danh sách việc chưa hoàn thành trong checklist hoặc thông điệp cảnh báo đang mở. |
| `proposals` | `list[AssistantProposalOut]` | Danh sách đề xuất thay thế Smart Notice đã được Backend xác minh (`requires_confirmation = true`). |
| `requires_confirmation` | `bool` | `true` khi `proposals` không rỗng; mọi thay đổi lịch cần người có quyền xác nhận riêng. |
| `revision` | `int` | Revision hiện tại của chuyến đi (không thay đổi sau lượt chat). |
| `generated_at` | `string` | ISO-8601 theo múi giờ `Asia/Ho_Chi_Minh`. |

---

## 2. Nhóm Intent được hỗ trợ (BE06.1)

| Nhóm Intent | Ví dụ câu hỏi hỗ trợ | Nguồn dữ liệu từ Authorized Snapshot |
|---|---|---|
| **Phương tiện & Giờ tập trung** (`BE061-R01`) | *"Đi xe gì?"*, *"Nhà xe nào?"*, *"Đi xe khách hay máy bay?"*, *"Mấy giờ tới Đà Lạt?"*, *"Bao giờ tới nơi?"*, *"Chuyến về lúc nào?"*, *"Mấy giờ về Sài Gòn?"*, *"Xe về xuất phát ở đâu?"*, *"Tập trung ở bến xe nào?"*, *"Khi nào phải có mặt ở bến xe?"* | `transportation[]` (`direction`, `transport_mode`, `provider_name`, `service_name`, `departure_location`, `arrival_location`, `departure_at`, `arrival_at`, `meeting_location`, `meeting_at`, `meeting_time_source`, `passenger_count`, `booking_status`, `verification_status`), fallback `days[].fixed_events` (`MEETING`). |
| **Ngân sách & Chi phí** (`BE061-R02`, `R02`, `R04`) | *"Tổng chi phí chuyến đi bao nhiêu?"*, *"Ngân sách còn bao nhiêu?"*, *"Tụi mình còn dư bao nhiêu?"*, *"Mỗi người/mỗi đứa bao nhiêu?"*, *"Tiền xe chiều đi/chiều về/hai chiều?"*, *"Giá vé xe chiều đi mỗi người?"*, *"Tiền phòng bình quân mỗi người?"*, *"Đã chi thực tế bao nhiêu?"*, *"Có vượt ngân sách không?"* | Phân tích đủ 3 chiều (loại chi phí × chiều đi/về/hai chiều × cả nhóm/mỗi người/mỗi phòng/mỗi đêm) từ `transportation[]`, `accommodations[]`, `budget_summary`, `party_size`, `accommodation_required`. Không coi thiếu dữ liệu là miễn phí `0 ₫`. |
| **Đặt chỗ & Sức chứa nhóm** (`BE061-R03`) | *"Còn vé nào chưa đặt?"*, *"Vé chiều về đặt chưa?"*, *"Đặt homestay chưa?"*, *"Phòng đã xác nhận chưa?"*, *"Có đủ chỗ cho cả nhóm không?"*, *"Còn thiếu bao nhiêu vé?"* | `bookings[]`, `transportation[]`, `accommodations[]`, `party_size`. |
| **Lưu trú** | *"Ở homestay nào?"*, *"Khách sạn địa chỉ ở đâu?"*, *"Mấy giờ nhận phòng, trả phòng?"* | `accommodations[]` (`name`, `address`, `checkin_at`, `checkout_at`, `nights`, `room_count`, `unit_count`, `room_capacity`, `booking_status`, `verification_status`). |
| **Checklist** | *"Tôi còn phải chuẩn bị gì?"*, *"Checklist còn thiếu gì?"*, *"Còn vật dụng nào chưa đánh dấu?"* | `checklist[]` (đã loại bỏ vật dụng cá nhân của thành viên khác và ẩn PII). |
| **Lịch trình & Ngày di chuyển** (`BE061-R04`, `R01`, `R03`) | *"Hôm nay/Hnay đi đâu?"*, *"Mai đi đâu?"*, *"Ngày mai đi đâu?"*, *"Hoạt động tiếp theo là gì?"*, *"Ngày 2 có gì?"* | `days[]` gồm cả `fixed_events[]` (hợp nhất sự kiện qua đêm theo `event_id`) và `items[]`, so sánh với đồng hồ server `current_time` (`Asia/Ho_Chi_Minh`) để phân biệt đang diễn ra, sắp diễn ra, chưa bắt đầu và đã kết thúc. |
| **Check-in thành viên** | *"Ai chưa check-in?"*, *"Có ai chưa check-in không?"* | `members[]`, `checkins[]`, `current_item_id`. |
| **Smart Notice & Thời tiết** | *"Có cảnh báo thời tiết không?"*, *"Có thay đổi lịch trình nào không?"*, *"Có mưa ở khách sạn không?"* | `notices[]` đã lọc quyền người dùng, còn mở, chưa lỗi thời và đã được Backend xác minh (`verified == true`). |
| **Từ chối thao tác ghi** (`BE061-R05`) | *"Đặt vé giúp tôi"*, *"Hủy phòng đi"*, *"Đổi lịch ngay"*, *"Đánh dấu tất cả checklist"* | Từ chối thực thi ghi dữ liệu, hướng dẫn người dùng tự xác nhận trên màn hình tương ứng. |

---

## 3. Quy ước trạng thái & tính toán chuẩn hóa

### 3.1. Chuẩn hóa trạng thái đặt chỗ (`booking_status`)

| Giá trị lưu trữ | Nhãn tiếng Việt trả về | Lưu ý |
|---|---|---|
| `CONFIRMED` | `đã xác nhận` | Không đồng nghĩa với đã kiểm tra nhà cung cấp bên ngoài trừ khi `verification_status == PROVIDER_VERIFIED`. |
| `PENDING` | `đang chờ xác nhận` | |
| `NOT_BOOKED` | `chưa đặt` | Phân biệt tuyệt đối với `UNKNOWN`. |
| `CANCELLED` | `đã hủy` | |
| `NOT_REQUIRED` | `không cần đặt` | VD: xe riêng, xe máy. |
| `UNKNOWN` | `chưa có thông tin` | **Tuyệt đối không** trả là `chưa đặt`. |

### 3.2. Công thức số dư ngân sách dự toán vs thực chi (`BE061-R02`)

- **Còn lại theo thực chi:** `total_budget - actual_expenses_total`.
- **Còn lại theo dự toán (khi có khoảng giá đầy đủ, không có `has_unknown_costs` và không có `has_lower_bound_costs`):**
  - `remaining_projected_min = total_budget - estimated_max_total`
  - `remaining_projected_max = total_budget - estimated_min_total`
- **Khi `estimated_max_total == null` (còn khoản chưa rõ giá hoặc cận dưới):** không tự tạo cận dưới cho số tiền còn lại; chỉ báo mức dư tối đa (nếu `estimated_min_total <= total_budget`) hoặc mức vượt tối thiểu (nếu `estimated_min_total > total_budget`) kèm cảnh báo còn khoản chưa xác định.

### 3.3. Ngữ nghĩa thời gian cho *"Hoạt động tiếp theo là gì?"* (`BE06.1-R R01`)

- Thời gian hiện tại luôn do server lấy từ `Asia/Ho_Chi_Minh` và gắn vào `snapshot["current_time"]` (client **không được** gửi `current_time` qua request body — trả `422`).
- Quy tắc khoảng nửa mở `[start_dt, end_dt)`:
  - `start_dt <= now < end_dt`: báo hoạt động **hiện đang diễn ra** kèm hoạt động sắp tới kế tiếp.
  - `now >= end_dt` hoặc `status` là `COMPLETED`/`SKIPPED`/`CANCELLED`: không bao giờ trả lại làm hoạt động tiếp theo.
  - Sự kiện qua đêm (`continues_next_day` / `is_continuation` cùng `event_id`) được hợp nhất thành 1 khoảng liên tục duy nhất.
  - Nếu hết lịch trong ngày, tự động tìm sự kiện hợp lệ gần nhất ở các ngày tiếp theo trong chuyến đi; nếu trước ngày khởi hành, báo chuyến đi chưa bắt đầu kèm hoạt động đầu tiên; nếu sau khi kết thúc, báo chuyến đi đã kết thúc.

### 3.4. Phân biệt thiếu dữ liệu chi phí với miễn phí (`BE06.1-R R04`)

- Không có dữ liệu lưu trú → `"Chuyến đi chưa có thông tin lưu trú để tính chi phí."` (không trả `0 ₫`).
- Không có dữ liệu phương tiện → `"Chưa có thông tin phương tiện hoặc giá vé để tính chi phí di chuyển."` (không trả `0 ₫`).
- `accommodation_required == false` → thông báo không cần lưu trú.
- Tất cả booking đã `CANCELLED` → thông báo đã hủy, không tính chi phí.
- Chỉ hiển thị `0 ₫` khi có hoạt động/dịch vụ thực sự miễn phí (`ticket_price = 0` / `unit = "free"`).

---

## 4. Mở rộng tối thiểu Authorized Snapshot (`assistant_context.py`)

Chỉ bổ sung các trường phi nhạy cảm đã được Backend tính sẵn:
- Top-level: `party_size`, `current_time` (ISO-8601 `+07:00` do server sinh), `accommodation_required`.
- Trong `accommodations[]`: `price_per_room_per_night`.
- Trong `budget_summary`: `per_person_estimated`, `budget_warnings` (đã qua `_sanitize_nested()`).

Toàn bộ danh sách cấm (`notes`, `booking_code`, `pnr`, `payment`, `password`, `token`, `jwt`, `secret`, `api_key`, `cccd`, `passport`, `phone`, `email`, tọa độ check-in cá nhân) và cơ chế redact PII trên văn bản tự do được bảo toàn nguyên vẹn.
