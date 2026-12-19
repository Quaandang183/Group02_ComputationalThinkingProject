# BE04.5 API Contract — Backend API Completion & Data Integrity

> **Phiên bản:** BE04.5 (tích hợp trên nền BE01–BE04 & BE05.1)
> **Nhánh Backend:** `Backend`
> **Phạm vi:** 5 API hoàn thiện cho Frontend PR #35 + tăng cường bảo mật Assistant Context (BE045-06).

---

## 1. Tổng quan Endpoint & Xác thực

Tất cả endpoint yêu cầu `Authorization: Bearer <access_token>` (JWT) và không nhận `user_id` từ client để quyết định tài khoản thao tác.

| Mã | Method & URL | Quyền truy cập | Mục đích |
|---|---|---|---|
| **BE045-01** | `PATCH /api/v1/trips/{trip_id}/checklist` | `OWNER`, `MEMBER` của chuyến đi | Cập nhật checklist chung (tick/untick, thêm/sửa/xóa mục tự thêm) có OCC `expected_revision` |
| **BE045-02** | `PUT /api/v1/auth/me` *(và `/api/auth/me`)* | Chính user đang đăng nhập | Cập nhật từng phần hồ sơ (`full_name`, `email`, `bio`, `avatar_url`, `preferences`) |
| **BE045-03** | `DELETE /api/v1/auth/me` *(và `/api/auth/me`)* | Chính user đang đăng nhập (xác thực lại mật khẩu) | Xóa tài khoản an toàn (chặn nếu còn dữ liệu chuyến đi/nhóm/tài chính) |
| **BE045-04** | `DELETE /api/v1/trips/{trip_id}/expenses/{expense_id}` | `OWNER` của chuyến hoặc `PAYER` của khoản chi | Xóa khoản chi chưa quyết toán và tính lại toàn bộ sổ công nợ |
| **BE045-05** | `PATCH /api/v1/trips/{trip_id}/settlements/{settlement_id}` | **Chỉ người nhận tiền (`to_user_id` / Creditor)** | Xác nhận đã nhận đủ tiền cho một transfer hợp lệ (idempotent, bền vững DB) |
| **BE045-06** | `POST /api/v1/trips/{trip_id}/assistant/chat` | `OWNER`, `MEMBER` của chuyến đi | Bảo toàn contract BE-04; lọc tuyệt đối `notes`, `booking_code`, thanh toán, CCCD, secret |

---

## 2. Ma trận Phân quyền (Authorization Matrix)

| Hành động | Chưa đăng nhập | Người ngoài trip | Member khác | Payer | Creditor (`to_user_id`) | Owner |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| `PATCH /trips/{id}/checklist` | `401` | `404` | `200` | `200` | `200` | `200` |
| `PUT /auth/me` | `401` | N/A *(chỉ chính mình)* | — | — | — | — |
| `DELETE /auth/me` | `401` | N/A *(chỉ chính mình)* | — | — | — | — |
| `DELETE /trips/{id}/expenses/{eid}` | `401` | `404` | `403` | `200` *(chưa settle)* | `403` *(nếu không phải owner/payer)* | `200` *(chưa settle)* |
| `PATCH /trips/{id}/settlements/{sid}` | `401` | `404` | `403` | `403` *(nếu là debtor)* | **`200`** | `403` *(nếu owner không phải người nhận)* |

---

## 3. Chi tiết từng Endpoint

### 3.1. BE045-01 — `PATCH /api/v1/trips/{trip_id}/checklist`

#### Request JSON
```json
{
  "expected_revision": 2,
  "checklist": [
    {
      "checklist_id": "chk_1",
      "label": "Mang theo CCCD",
      "category": "Chuẩn bị",
      "checked": true,
      "source": "SYSTEM"
    },
    {
      "checklist_id": "chk_custom_1766000001",
      "label": "Mang theo sạc dự phòng",
      "category": "Tự thêm",
      "checked": false,
      "is_custom": true
    }
  ]
}
```

#### Validation & Business Rules
- `extra="forbid"`: từ chối mọi trường nội bộ như `booking_id`, `owner_user_id`, `user_id` (`422`).
- `checklist`: tối đa **200 mục**; `checklist_id` duy nhất (1–100 ký tự), `label` (1–300 ký tự), `category` (1–80 ký tự), **`checked` là trường bắt buộc kiểu `boolean` chặt (`strict=True`)** — thiếu `checked`, `null`, `"false"` hoặc `0` đều trả `422 VALIDATION_ERROR` và giữ nguyên dữ liệu/revision cũ.
- **Bảo vệ mục `SYSTEM` và `LOGISTICS`:** Không cho phép xóa (`422 PROTECTED_CHECKLIST_ITEM`), không cho phép đổi `source`/`label`/`category`, không cho phép tạo mới item có prefix `logi_` hoặc `chk_<số>` (`422 FORBIDDEN_SYSTEM_CHECKLIST_ID`) hoặc giả mạo `source="SYSTEM"|"LOGISTICS"` (`422 FORBIDDEN_SOURCE_SPOOFING`).
- **Không tự xác nhận booking:** Đánh dấu `checked: true` trên mục `logi_book_*` chỉ cập nhật checklist, không đổi `booking_status`.
- **Chuyến đi `COMPLETED`:** Bị từ chối (`409`).
- **Chính sách Revision & Tương thích Client cũ:**
  - Nếu gửi `expected_revision` và khác `revision` hiện tại → `409 CONCURRENT_MODIFICATION`.
  - Nếu dữ liệu sau xử lý không thay đổi → `200 OK` nhưng **không tăng `revision`**.
  - **Giới hạn tương thích client cũ chưa gửi `expected_revision`:** Backend tự động bảo toàn các mục tự thêm do **thành viên khác** vừa tạo (không cho phép xóa âm thầm). Để xóa mục tự thêm của thành viên khác hoặc đảm bảo đồng bộ tuyệt đối, client **nên luôn gửi `expected_revision`**.

#### Response JSON (`200 OK`)
```json
{
  "trip_id": "trip-uuid",
  "revision": 3,
  "checklist": [
    {
      "checklist_id": "chk_1",
      "label": "Mang theo CCCD",
      "category": "Chuẩn bị",
      "checked": true,
      "source": "SYSTEM",
      "is_custom": false
    },
    {
      "checklist_id": "chk_custom_1766000001",
      "label": "Mang theo sạc dự phòng",
      "category": "Tự thêm",
      "checked": false,
      "source": "USER",
      "is_custom": true
    }
  ]
}
```

---

### 3.2. BE045-02 — `PUT /api/v1/auth/me` (và `GET /api/v1/auth/me`)

#### Request JSON (Cập nhật từng phần — mọi trường đều tùy chọn)
```json
{
  "full_name": "Nguyễn Văn A",
  "email": "example@gmail.com",
  "bio": "Thích du lịch khám phá",
  "avatar_url": "../../images/avatars/avatar.png",
  "preferences": {
    "travel_styles": ["Chill", "Khám phá"],
    "language": "vi-VN",
    "currency": "VND"
  },
  "current_password": "CurrentPassword@2026"
}
```

#### Validation & Business Rules
- `extra="forbid"`: từ chối `user_id`, `id`, `role`, `password`, `hashed_password`, `created_at` (`422`).
- **Cập nhật từng phần:** Chỉ ghi đè các trường xuất hiện trong request; cập nhật từng phần trong `preferences` vẫn giữ nguyên các khóa `preferences` còn lại.
- **Đổi Email đăng nhập (thứ tự chống dò quét email — R05):**
  - Gửi trùng email hiện tại của chính mình → không cần `current_password`.
  - Đổi sang email khác email hiện tại → **xác thực lại mật khẩu TRƯỚC khi kiểm tra trùng email** để tránh lộ email đã đăng ký:
    1. Validate định dạng `EmailStr` (`422`).
    2. Tài khoản OAuth không có mật khẩu cục bộ → `403 REAUTH_NOT_SUPPORTED`.
    3. Thiếu `current_password` → `403 REAUTH_REQUIRED` (nhất quán dù email đích đã tồn tại hay chưa).
    4. Sai `current_password` → `403 INVALID_PASSWORD` (nhất quán dù email đích đã tồn tại hay chưa).
    5. Sau khi xác thực thành công mới kiểm tra trùng email → trùng trả `409 EMAIL_ALREADY_EXISTS` và rollback toàn bộ thay đổi.
- **`avatar_url`:** Chấp nhận `http://`, `https://`, `null`/`""`, và đường dẫn avatar mặc định của Frontend (`../../images/avatars/<file>.(png|jpg|jpeg|webp|gif|svg)` hoặc `/images/avatars/...`). Từ chối `javascript:`, `vbscript:`, `data:`, `file:`, `..` traversal, ký tự HTML (`422`).
- **`language` (`vi-VN`|`en-US`|`vi`|`en`) & `currency` (`VND`|`USD`):** Chỉ là cài đặt hiển thị, **không tự quy đổi ngân sách của các chuyến đi hiện có**.

#### Response JSON (`200 OK`)
```json
{
  "id": "usr-uuid",
  "user_id": "usr-uuid",
  "email": "example@gmail.com",
  "full_name": "Nguyễn Văn A",
  "avatar_url": "../../images/avatars/avatar.png",
  "bio": "Thích du lịch khám phá",
  "created_at": "2026-12-18T06:00:00+00:00",
  "preferences": {
    "travel_styles": ["Chill", "Khám phá"],
    "food_preferences": [],
    "budget_level": "Trung bình",
    "disliked_tags": [],
    "language": "vi-VN",
    "currency": "VND"
  }
}
```

---

### 3.3. BE045-03 — `DELETE /api/v1/auth/me`

#### Request JSON
```json
{
  "reason": "user_requested",
  "password": "CurrentPassword@2026"
}
```

#### Business & Safety Rules
- **Xác thực lại bắt buộc:**
  - Tài khoản OAuth / không có mật khẩu cục bộ → `403 OAUTH_REAUTH_UNSUPPORTED` (tuyệt đối không bỏ qua xác thực).
  - Thiếu `password` hoặc để trống → `422 PASSWORD_REQUIRED`.
  - Sai `password` → `403 INVALID_PASSWORD`.
- **Bảo vệ dữ liệu nhóm & khóa đồng thời (R06):**
  - Thực hiện xác thực mật khẩu trước khi mở khóa ghi để giữ transaction ngắn; sau đó khóa độc quyền bản ghi `User` (`SELECT ... FOR UPDATE` trên PostgreSQL / write lock trên SQLite) trong cùng transaction kiểm tra ràng buộc và xóa.
  - Nếu user còn bất kỳ `Trip` (owner), `TripMember`, `Expense`, `ExpenseSplit`, `ActivityCheckin`, hoặc `TripSettlement` → trả **`409 ACCOUNT_HAS_ACTIVE_DATA`** kèm `blocking_reasons` (không tự chuyển quyền trưởng nhóm, không tự xóa chuyến đi/tài chính). Lỗi `IntegrityError` cũng rollback và trả `409`.
- Nếu không có ràng buộc nghiệp vụ: xóa an toàn `UserFavorite`, `Notification`, `UserProfile`, `User` trong 1 transaction. Token cũ ngay lập tức trả `401` trên cả `/api/v1/auth/me` lẫn `/api/auth/me`.

#### Response JSON (`200 OK`)
```json
{
  "deleted": true
}
```

---

### 3.4. BE045-04 — `DELETE /api/v1/trips/{trip_id}/expenses/{expense_id}`

#### Business Rules
- Chỉ `OWNER` chuyến đi hoặc `PAYER` khoản chi được xóa (`403` cho member khác, `404` cho người ngoài hoặc `expense_id` không thuộc `trip_id`).
- Chuyến đi `COMPLETED` → `409`.
- **Chặn xóa sau quyết toán (`409 EXPENSE_ALREADY_SETTLED`):**
  - Nếu có `ExpenseSplit` của thành viên khác (`user_id != payer_id`, `owed_amount > 0`) đã `is_settled = true`, HOẶC
  - Nếu khoản chi nằm trong kỳ đã có `TripSettlement` xác nhận (`expense.id <= settlement.max_expense_id`).
  - *Lưu ý:* Phần tự chia của chính `payer` (`user_id == payer_id`) **không** bị hiểu nhầm là đã quyết toán.
- Xóa nguyên tử khoản chi và toàn bộ `ExpenseSplit` con; giữ nguyên `total_budget`; trả lại sổ tài chính đã tính lại.

#### Response JSON (`200 OK`)
Trả về `{"deleted": true, "deleted_expense_id": 12, ...summary}` (cùng cấu trúc với `GET /api/v1/trips/{trip_id}/expenses`).

---

### 3.5. BE045-05 — `GET /api/v1/trips/{trip_id}/expenses` & `PATCH /api/v1/trips/{trip_id}/settlements/{settlement_id}`

#### `GET /api/v1/trips/{trip_id}/expenses` Response (`200 OK`)
```json
{
  "trip_id": "trip-uuid",
  "currency": "VND",
  "ledger_version": "a1b2c3d4e5f60708",
  "total_expenses": 1000000.0,
  "total_budget": 5000000.0,
  "remaining_budget": 4000000.0,
  "expenses": [],
  "by_category": {"food": 1000000.0},
  "balances": [
    {"user_id": "user-a", "net_amount": 500000.0},
    {"user_id": "user-b", "net_amount": -500000.0}
  ],
  "transfers": [
    {
      "settlement_id": "stl_9f8e7d_1234567890abcdef12",
      "from_user_id": "user-b",
      "to_user_id": "user-a",
      "amount": 500000.0,
      "is_settled": false,
      "settled_at": null
    }
  ],
  "settlements": [
    {
      "settlement_id": "stl_9f8e7d_000011112222333344",
      "trip_id": "trip-uuid",
      "from_user_id": "user-c",
      "to_user_id": "user-a",
      "amount": 300000.0,
      "currency": "VND",
      "is_settled": true,
      "settled_at": "2026-12-18T07:00:00+00:00",
      "confirmed_by_user_id": "user-a"
    }
  ],
  "members": []
}
```

#### `PATCH /api/v1/trips/{trip_id}/settlements/{settlement_id}` Request JSON
```json
{
  "is_settled": true,
  "amount": 500000,
  "from_user_id": "user-b",
  "to_user_id": "user-a",
  "expected_ledger_version": "a1b2c3d4e5f60708"
}
```

#### Chính sách Settlement & Idempotency
- **Backend là nguồn dữ liệu chính thức:** `amount`, `from_user_id`, `to_user_id` nếu client gửi lên bắt buộc khớp tuyệt đối giá trị Backend tính bằng `Decimal` (sai lệch → `422`). Chỉ hỗ trợ thanh toán toàn bộ 1 transfer (`is_settled: true`, `amount > 0`).
- **Creditor-only:** Chỉ `to_user_id` (người nhận tiền) được xác nhận (`403` cho debtor và mọi thành viên khác).
- **Ledger-bound `settlement_id` (chống tái sử dụng ID sau xóa + tạo lại — R01):** Mã dạng `stl_<trip_tag>_<hash>` gắn với `trip_id`, bộ đếm đơn điệu `_finance_revision` (tăng mỗi lần thêm/xóa khoản chi), digest toàn bộ `expenses + splits`, `(from_user_id, to_user_id, amount)` và `pair_seq`:
  - `settlement_id` ổn định khi sổ chi tiêu không thay đổi; xóa rồi tạo lại khoản chi giống hệt luôn sinh `settlement_id` và `ledger_version` mới.
  - `settlement_id` thuộc trip khác hoặc sai định dạng → `404 SETTLEMENT_NOT_FOUND`.
  - Chi phí thay đổi sau khi client tải danh sách (kể cả xóa rồi tạo lại giống hệt) → `409 STALE_SETTLEMENT` (yêu cầu client tải lại `GET /expenses`).
  - Gửi lại cùng `settlement_id` đã xác nhận (retry sau timeout) → `200 OK` với `"already_settled": true`, **không tạo bản ghi trùng** (được bảo vệ kép bởi `lock_trip` + `UNIQUE (trip_id, settlement_key)`).

---

### 3.6. Chuẩn hóa Lỗi Validation (`422`) & Quyền riêng tư Assistant (R02 & R03)

- **HTTP `422 VALIDATION_ERROR` (R02):** Toàn bộ lỗi validation chỉ trả allowlist `{loc, msg, type}` trong `detail` và `{field, message, type}` trong `error.details`. Tuyệt đối **không** trả trường `input`, `ctx` hay phản hồi lại chuỗi mật khẩu/token/secret người dùng gửi lên.
- **Assistant Context Privacy (R03):** Ngoài allowlist trường (`days[].fixed_events[]` không chứa `notes`) và lọc key nhạy cảm, các trường văn bản tự do trong Assistant Context (`checklist[].label`, `fixed_events[].title`, `notices[].message`, ...) được áp dụng redaction cho email, số điện thoại VN, CCCD/hộ chiếu, số thẻ, JWT/Bearer/API token và mã bí mật có nhãn (`[REDACTED]`), đồng thời giữ nguyên ngày tháng, giờ, số tiền, khoảng cách, số lượng thành viên và không chỉnh sửa dữ liệu gốc trong DB. *(Lưu ý giới hạn: redaction dựa trên mẫu regex giảm thiểu rò rỉ rõ ràng nhưng không thể phát hiện tuyệt đối mọi PII viết tự do không có cấu trúc/bị cố tình làm rối).*
- **Bất biến tài chính:** Thanh toán ghi vào bảng `trip_settlements`, **không tạo Expense giả**, **không đổi `total_expenses` hay `total_budget`**, không đánh dấu hàng loạt `ExpenseSplit`, và tổng `balances` toàn nhóm luôn bằng `0`.

#### Response JSON (`200 OK`)
```json
{
  "settlement": {
    "settlement_id": "stl_9f8e7d_1234567890abcdef12",
    "trip_id": "trip-uuid",
    "from_user_id": "user-b",
    "to_user_id": "user-a",
    "amount": 500000.0,
    "currency": "VND",
    "is_settled": true,
    "settled_at": "2026-12-18T07:10:00+00:00",
    "confirmed_by_user_id": "user-a"
  },
  "already_settled": false,
  "trip_id": "trip-uuid",
  "currency": "VND",
  "ledger_version": "...",
  "total_expenses": 1000000.0,
  "total_budget": 5000000.0,
  "remaining_budget": 4000000.0,
  "expenses": [],
  "by_category": {},
  "balances": [],
  "transfers": [],
  "settlements": [],
  "members": []
}
```

---

## 4. Các Thay Đổi Frontend (PR #35) Cần Thực Hiện

Qua kiểm tra mã nguồn Frontend PR #35 (`077d0ce`) — **Backend không chỉnh sửa Frontend trong BE04.5**, team Frontend cần điều chỉnh các điểm sau khi tích hợp:

1. **`frontend/src/js/services/expenses.service.js` (QUAN TRỌNG):**
   - Hiện tại `fetchTripExpenses()` tự tính lại `calculateMinimalSettlements(expenses, ...)` ở client và cache trạng thái tất toán vào `localStorage` (`tripwise_settlements_v1_*`).
   - **Cần sửa:** Trong Real API Mode, dùng trực tiếp `remote.balances`, `remote.transfers` (khoản còn nợ kèm `settlement_id`), `remote.settlements` (lịch sử đã thanh toán), `remote.total_expenses`, `remote.remaining_budget` từ Backend làm nguồn chân lý duy nhất; bỏ tự tính lại netting bằng float và bỏ dựa vào `localStorage` cho trạng thái tất toán.
   - Chỉ hiển thị nút `"Đánh dấu đã trả"` khi `currentUser.user_id === transfer.to_user_id` (người nhận tiền).
   - Khi nhận `409 STALE_SETTLEMENT`, hiển thị thông báo và tự gọi lại `fetchTripExpenses(tripId)`.
   - Gửi kèm `expected_ledger_version: summary.ledger_version` trong `PATCH /settlements/{settlement_id}`.

2. **`frontend/src/js/services/trips.service.js` & `itinerary.js`:**
   - Khi gọi `PATCH /api/v1/trips/{trip_id}/checklist`, gửi kèm `expected_revision: activeTrip.revision` và cập nhật `activeTrip.revision = res.revision` sau khi lưu thành công.
   - Khi nhận `409 CONCURRENT_MODIFICATION`, gọi lại `getTripDetail(tripId)` để đồng bộ checklist mới nhất của nhóm.
   - Không hiển thị nút xóa (`✕`) cho mục có `source === "SYSTEM"` hoặc `source === "LOGISTICS"`.

3. **`frontend/src/js/services/auth.service.js` & `profile.js`:**
   - Khi người dùng thay đổi **email đăng nhập** sang địa chỉ mới, hiển thị ô nhập `current_password` và gửi kèm trong `PUT /api/v1/auth/me` (nếu không đổi email thì không cần `current_password`).
   - Trên màn hình xóa tài khoản (`DELETE /api/v1/auth/me`), bắt buộc người dùng nhập mật khẩu xác nhận trước khi gửi request; hiển thị rõ lý do khi Backend trả `409 ACCOUNT_HAS_ACTIVE_DATA` hoặc `403 OAUTH_REAUTH_UNSUPPORTED`.

4. **`frontend/src/js/services/trips.service.js` (Assistant BE-04):**
   - Nhắc lại từ `BE04_API_CONTRACT.md`: gọi đúng `/api/v1/trips/{trip_id}/assistant/chat` với body `{ "message": "..." }` (không gửi thêm trường `question`).

---

## 5. Ví dụ Tích hợp Frontend (Fetch)

```javascript
// 1. Cập nhật checklist có OCC
const resChecklist = await apiRequest(`/api/v1/trips/${tripId}/checklist`, {
  method: 'PATCH',
  body: { checklist: nextChecklist, expected_revision: activeTrip.revision },
  auth: true
});
activeTrip.revision = resChecklist.revision;
activeTrip.checklist = resChecklist.checklist;

// 2. Xác nhận nhận tiền công nợ (chỉ creditor gọi)
const resSettle = await apiRequest(`/api/v1/trips/${tripId}/settlements/${transfer.settlement_id}`, {
  method: 'PATCH',
  body: {
    is_settled: true,
    amount: transfer.amount,
    from_user_id: transfer.from_user_id,
    to_user_id: transfer.to_user_id,
    expected_ledger_version: ledger.ledger_version
  },
  auth: true
});
```

---

## 6. Thứ tự Migration Database (PostgreSQL / Supabase)

1. `backend/app/database/migrations/20261217_01_be01r_trip_revision_and_cost_default.sql`
2. `backend/app/database/migrations/20261217_03_places_metadata.sql`
3. `backend/app/database/migrations/20261218_04_be045_profile_and_settlements.sql`

> Luôn sao lưu trước khi chạy, chạy trên staging trước khi áp dụng production, và ưu tiên giữ lại bảng/cột khi rollback mã nguồn để tránh mất dữ liệu giao dịch.
