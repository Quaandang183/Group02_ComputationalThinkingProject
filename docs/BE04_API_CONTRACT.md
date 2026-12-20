# BE-04 API Contract — Trip Assistant Chatbot (Bàn giao Frontend)

> **Phiên bản:** BE-04 (Read-Only Authorized Trip Assistant API)
> **Nhánh Backend:** `Backend` (tích hợp trên nền BE-01.5 / BE-02 / BE-03)
> **Lưu ý JSON:** Toàn bộ Request/Response JSON bên dưới được trích xuất trực tiếp từ kết quả chạy integration test thực tế (`TestClient` + SQLite in-memory, không gọi API live).

---

## 1. Endpoint & Xác thực

| Thuộc tính | Giá trị |
| :--- | :--- |
| **Method & Path** | `POST /api/v1/trips/{trip_id}/assistant/chat` |
| **Authentication** | Bắt buộc: `Authorization: Bearer <access_token>` (JWT) |
| **Authorization** | Chỉ **Chủ chuyến đi (`OWNER`)** hoặc **Thành viên đang hoạt động (`MEMBER`)** của `trip_id` mới được gọi. Người ngoài chuyến, user đã bị xóa khỏi nhóm, hoặc `trip_id` không tồn tại đều nhận **HTTP 404** (chống IDOR/enumeration). |
| **Rate Limit** | `30/minute` theo `user_id` từ JWT (fallback IP), vượt ngưỡng trả **HTTP 429**. |
| **Chế độ dữ liệu** | **Chỉ đọc (Read-Only)**: Chatbot không bao giờ tự đặt vé, hủy phòng, sửa lịch, check-in, đánh dấu checklist hay thay đổi `revision`. |
| **Lịch sử chat** | Backend chưa lưu lịch sử chat vào DB trong BE-04; Frontend giữ lịch sử tạm theo phiên (session) hiện tại. |

### Lưu ý đồng bộ với Frontend hiện có (`origin/frontend`)
Qua kiểm tra read-only `frontend/src/js/services/trips.service.js` và `frontend/src/js/features/trips/assistant.js`:
1. **Đường dẫn API:** `trips.service.js` hiện đang gọi `/api/v1/trips/${tripId}/assistant` — cần cập nhật sang đường dẫn chuẩn **`/api/v1/trips/${tripId}/assistant/chat`**.
2. **Body gửi lên:** `trips.service.js` hiện đang gửi `{ message, question }` — BE-04 áp dụng `extra="forbid"` để chặn injection nên Frontend **chỉ gửi** `{ "message": "..." }` (và tùy chọn `"current_item_id"`). **Không** gửi `question`, `user_id`, `role`, `snapshot`, `system_prompt`.
3. **Đọc phản hồi:** Dùng trường `res.answer` làm nội dung chính, đồng thời hiển thị `res.reminders` và `res.proposals` khi `res.requires_confirmation === true`.

---

## 2. Request JSON Schema

```json
{
  "message": "Ai chưa check-in?",
  "current_item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc"
}
```

| Trường | Kiểu | Bắt buộc | Quy tắc validation |
| :--- | :--- | :---: | :--- |
| `message` | `string` | Có | Tự động `strip()` khoảng trắng hai đầu; độ dài sau strip từ **1 đến 1000 ký tự**; hỗ trợ đầy đủ Unicode tiếng Việt. |
| `current_item_id` | `string \| null` | Không | Nếu truyền: tối đa 64 ký tự và **phải thuộc đúng `trip_id`** (nếu không thuộc chuyến đi -> HTTP 422 `INVALID_CURRENT_ITEM`). |
| *Trường lạ khác* | — | **Cấm** | Mọi trường ngoài schema (`user_id`, `role`, `snapshot`, `system_prompt`, `question`, ...) đều bị từ chối bằng **HTTP 422 `VALIDATION_ERROR`**. |

---

## 3. Response JSON Schema (`200 OK`)

| Trường | Kiểu | Mô tả |
| :--- | :--- | :--- |
| `trip_id` | `string` | Mã chuyến đi đã xác thực. |
| `answer` | `string` | Câu trả lời tiếng Việt từ `assistant_service`. |
| `reminders` | `string[]` | Danh sách nhắc nhở ngắn (ví dụ: mục checklist chưa hoàn thành hoặc cảnh báo đang mở). |
| `proposals` | `AssistantProposalOut[]` | Danh sách đề xuất đổi địa điểm **đã được Backend xác minh** từ Smart Notice đang mở của chính user. |
| `requires_confirmation` | `boolean` | `true` khi `proposals.length > 0`. Chatbot không tự đổi lịch; UI cần hiển thị nút xác nhận/bỏ qua. |
| `revision` | `integer` | Revision hiện tại của chuyến đi (không bị tăng khi hỏi chat). |
| `generated_at` | `string` | Thời điểm tạo phản hồi theo ISO-8601 múi giờ `Asia/Ho_Chi_Minh` (`+07:00`). |

Mỗi phần tử trong `proposals`:
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "notice_id": "1",
  "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc",
  "replacement_place_id": "pl_cafe",
  "requires_confirmation": true
}
```

---

## 4. Ví dụ Request/Response thực tế từ Integration Test

### 4.1 Hỏi lịch trình hôm nay
**Request:**
```json
{
  "message": "Hôm nay đi đâu?"
}
```
**Response (`200 OK`):**
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "08:30 – Thác Datanla.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

### 4.2 Hỏi checklist còn thiếu (có `reminders`)
**Request:**
```json
{
  "message": "Checklist còn thiếu gì?"
}
```
**Response (`200 OK`):**
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "Còn 2 việc chưa xong: Đặt vé máy bay chiều về, Mang áo ấm.",
  "reminders": [
    "Đặt vé máy bay chiều về",
    "Mang áo ấm"
  ],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

### 4.3 Hỏi trạng thái booking (xe khách, máy bay, lưu trú)
**Vé xe chiều đi (CONFIRMED):**
```json
// Request
{ "message": "Đặt vé xe chưa?" }

// Response (200 OK)
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "Vé xe chiều đi: đã xác nhận.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

**Vé máy bay chiều về (NOT_BOOKED):**
```json
// Request
{ "message": "Vé máy bay đã đặt chưa?" }

// Response (200 OK)
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "Vé máy bay chiều về: chưa đặt.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

**Phòng lưu trú (PENDING):**
```json
// Request
{ "message": "Đặt phòng chưa?" }

// Response (200 OK)
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "Homestay Rừng Thông: đang chờ xác nhận.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

### 4.4 Hỏi dữ liệu chưa có (chưa có vé tàu)
**Request:**
```json
{
  "message": "Đặt vé tàu chưa?"
}
```
**Response (`200 OK`):**
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "TripWise chưa có dữ liệu đặt vé tàu cho chuyến này.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

### 4.5 Hỏi check-in nhóm (truyền `current_item_id`)
**Request:**
```json
{
  "message": "Ai chưa check-in?",
  "current_item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc"
}
```
**Response (`200 OK`):**
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "2/3 thành viên đã check-in. Còn 1 người chưa check-in: Lê Chi.",
  "reminders": [],
  "proposals": [],
  "requires_confirmation": false,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```
> **Lưu ý UI:** Nếu chuyến đi trong ngày có từ 2 điểm tham quan trở lên và Frontend không gửi `current_item_id`, trợ lý sẽ trả lời yêu cầu người dùng chọn điểm cần xem trong lịch hôm nay (không tự chọn ngẫu nhiên).

### 4.6 Cảnh báo thời tiết kèm đề xuất cần xác nhận (`proposals`)
**Request:**
```json
{
  "message": "Hôm nay có mưa hay cảnh báo gì không?"
}
```
**Response (`200 OK`):**
```json
{
  "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
  "answer": "Dự báo mưa lớn tại Thác Datanla, gợi ý chuyển sang Cà Phê Tùng Trong Nhà. Người có quyền cần xác nhận trước khi lịch thay đổi.",
  "reminders": [
    "Dự báo mưa lớn tại Thác Datanla, gợi ý chuyển sang Cà Phê Tùng Trong Nhà."
  ],
  "proposals": [
    {
      "trip_id": "adc0b19b-056c-409e-9eb2-3e1d5dabba05",
      "notice_id": "1",
      "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc",
      "replacement_place_id": "pl_cafe",
      "requires_confirmation": true
    }
  ],
  "requires_confirmation": true,
  "revision": 1,
  "generated_at": "2027-01-11T08:30:00+07:00"
}
```

---

## 5. Hướng dẫn Frontend hiển thị & Xác nhận đề xuất

### 5.1 Hiển thị `reminders`
- Khi `reminders.length > 0`, hiển thị danh sách bullet/tag gọn bên dưới bong bóng trả lời (escape HTML chống XSS như `assistant.js` hiện tại đang làm).
- Không tự đánh dấu `checked = true` từ khung chat.

### 5.2 Hiển thị `proposals` & Luồng xác nhận qua `resolve-conflict`
- Khi `requires_confirmation === true` và `proposals.length > 0`, hiển thị thẻ đề xuất kèm 2 nút:
  - **"Áp dụng điểm thay thế"** -> gọi endpoint có sẵn:
    ```http
    POST /api/v1/trips/{proposal.trip_id}/resolve-conflict
    Authorization: Bearer <access_token>
    Content-Type: application/json

    {
      "notification_id": 1,
      "item_id": "a3bd237b-1d62-4ee5-8931-89c1b9dae1dc",
      "accept_alternative": true
    }
    ```
    *(Lưu ý: ép `Number(proposal.notice_id)` thành số nguyên cho trường `notification_id` theo contract `ResolveConflictRequest`).*
  - **"Giữ nguyên lịch / Bỏ qua"** -> gọi cùng endpoint với `"accept_alternative": false`.
- Sau khi `resolve-conflict` thành công, cập nhật lại state chuyến đi từ `updated_trip` trong response; các lượt hỏi chatbot tiếp theo sẽ không đề xuất lại thông báo đã xử lý/bỏ qua.
- **Không** gọi bất kỳ API mutation nào khác tự động từ màn hình chat.

---

## 6. Mã lỗi & Cách xử lý (Error Handling)

Mọi lỗi đều tuân thủ envelope chung của Backend (`detail` + `error.{code, message, details}`):

| HTTP | `error.code` | Ý nghĩa | Hành động khuyến nghị cho Frontend |
| :---: | :--- | :--- | :--- |
| `401` | `HTTP_401` | Thiếu token, token sai, hết hạn hoặc tài khoản bị vô hiệu hóa | Chuyển về màn hình đăng nhập / làm mới phiên. |
| `404` | `TRIP_NOT_FOUND` | Chuyến đi không tồn tại hoặc user không phải / không còn là thành viên | Hiển thị thông báo không tìm thấy chuyến đi và thoát về danh sách chuyến đi. |
| `422` | `VALIDATION_ERROR` | Tin nhắn rỗng, quá 1000 ký tự, hoặc gửi kèm trường cấm (`user_id`, `snapshot`, ...) | Hiển thị `error.message` dưới ô nhập liệu. |
| `422` | `INVALID_CURRENT_ITEM` | `current_item_id` không thuộc chuyến đi hiện tại | Xóa `current_item_id` đang cache cục bộ và cho phép người dùng hỏi lại. |
| `429` | `RATE_LIMIT_EXCEEDED` | Vượt quá 30 câu hỏi / phút / người dùng | Hiển thị thông báo tạm chờ, vô hiệu hóa nút gửi trong vài giây. |
| `500` | `INTERNAL_ERROR` | Lỗi truy vấn dữ liệu nội bộ | Hiển thị nút **Thử lại**. |
| `503` | `ASSISTANT_UNAVAILABLE` | Dịch vụ trợ lý tạm thời gặp lỗi nội bộ | Hiển thị thông báo thân thiện kèm nút **Thử lại** (không chứa stack trace). |

### Ví dụ lỗi `422` khi gửi tin nhắn rỗng
```json
{
  "detail": [
    {
      "type": "value_error",
      "loc": ["body", "message"],
      "msg": "Value error, Vui lòng nhập câu hỏi cho trợ lý TripWise.",
      "input": "   ",
      "ctx": { "error": {} }
    }
  ],
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Dữ liệu đầu vào không hợp lệ tại trường 'message'.",
    "details": [
      {
        "field": "message",
        "message": "Value error, Vui lòng nhập câu hỏi cho trợ lý TripWise.",
        "type": "value_error"
      }
    ]
  }
}
```

### Ví dụ lỗi `422` khi gửi trường cấm (`user_id`)
```json
{
  "detail": [
    {
      "type": "extra_forbidden",
      "loc": ["body", "user_id"],
      "msg": "Extra inputs are not permitted",
      "input": "fake"
    }
  ],
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Dữ liệu đầu vào không hợp lệ tại trường 'user_id'.",
    "details": [
      {
        "field": "user_id",
        "message": "Extra inputs are not permitted",
        "type": "extra_forbidden"
      }
    ]
  }
}
```
