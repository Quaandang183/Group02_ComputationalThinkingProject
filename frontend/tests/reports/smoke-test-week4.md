# Báo Cáo Smoke Test & Nghiệm Thu Cuối Dự Án — Tuần 4 (TripWise Frontend)

- **Ngày kiểm thử:** 2026-12-13
- **Phiên bản đóng gói:** Vite 8.3.8 MPA (`dist/`) + Capacitor 8.6.2 Android (`com.tripwise.app`)
- **Bộ script kiểm thử:**
  - Tuần 1: `python tests/week1/verify_images_paths.py`, `python tests/week1/check_links.py`
  - Tuần 2: `node tests/week2/test_e2e_week2_full.mjs`
  - Tuần 3: `node tests/week3/test_legal_pages.mjs`, `node tests/week3/test_e2e_week3_full.mjs`
  - Tuần 4: `node tests/week4/test_e2e_week4_full.mjs`

---

## 1. Kết Quả Tổng Hợp Tuần 4 (`test_e2e_week4_full.mjs`)

| Nhóm kịch bản | Kết quả | Bằng chứng thực tế ghi nhận |
| :--- | :---: | :--- |
| **`W4-E2E-01` — Auth & Legal** | **PASS** | `index.html` → `intro.html`; 2 liên kết `terms.html` & `privacy.html` in đậm, không gạch chân tím; đăng nhập `linh.nguyen@tripwise.vn` đồng bộ `"Linh Nguyễn"` lên `home.html`. |
| **`W4-E2E-02` — Core AI Planning & Low Budget** | **PASS** | Ngân sách `50.000 ₫` bị chặn ngay tại `plan.html` (`200.000`); tạo lịch Đà Lạt `3.000.000 ₫` → `proposal.html` đủ `% Match`, 6 nhóm ngân sách, cảnh báo, checklist → Re-plan lên `revision: 2` → Apply sang `itinerary.html`. |
| **`W4-E2E-03` — Map, Group QR, GPS, Smart Notice & Offline** | **PASS** | `map.html` render marker & polyline; banner Offline bật/tắt đúng theo sự kiện mạng; QR offline + mã `TW-DL88`; GPS `> 300m` bị chặn, `<= 300m` thành công và giữ khóa sau reload; Smart Notice đổi sang `"Bảo tàng Lâm Đồng"` tức thì. |
| **`W4-E2E-04` — Budget 6 Nhóm, Chia Tiền Lẻ, Account & Export PDF** | **PASS** | `budget.html` đủ 6 nhóm + 7 vòng tròn SVG + 0 `NaN`; `spending.html` chia lẻ `100.000 ₫ / 3` = `[33334, 33333, 33333]` (`exactTotal: true`), Settle bền vững sau reload & đồng bộ `1.150.000 ₫` sang `budget.html`; sửa hồ sơ `"Bảo Ngọc QA"`; khóa/mở khóa xóa tài khoản (`"XÓA"`) dọn sạch `tripwise_*` về `intro.html`; Xuất PDF tải thành công `TripWise_Tron_pho_ve_rung_Da_Lat.pdf` (`62.504 bytes`, `%PDF-`, tiếng Việt có dấu chuẩn). |
| **`W4-E2E-05` — Responsive 16/16 Màn Hình** | **PASS** | **48/48 viewport checks PASS** (`360×800`, `393×852`, `412×915`), `preview404s: []`, `consoleExceptions: []`. |

---

## 2. Kết Quả Hồi Quy Liên Tuần (Tuần 1 → Tuần 3)

| Bộ kiểm thử hồi quy | Trạng thái | Ghi chú |
| :--- | :---: | :--- |
| `verify_images_paths.py` (Tuần 1) | **PASS** | `broken=0` trên đủ 16 màn hình HTML, CSS & JS modules |
| `check_links.py` (Tuần 1) | **PASS** | `Broken local links: 0`, `Dead hash links (#): 0` |
| `test_e2e_week2_full.mjs` (Tuần 2) | **PASS** | `allPass: true`, `preview404Count: 0`, `consoleExceptionCount: 0` |
| `test_legal_pages.mjs` (Tuần 3) | **PASS** | `terms.html` & `privacy.html` đạt 100% ở `360×800`, `393×852`, `412×915` |
| `test_e2e_week3_full.mjs` (Tuần 3) | **PASS** | `W3-E2E-01 → W3-E2E-06` đạt `allPass: true`, bao gồm HTTP `429` |

---

## 3. Kết Luận Nghiệm Thu
Toàn bộ các hạng mục `P0`, `P1`, `P2` của Tuần 4 và hồi quy Tuần 1–3 đều đạt **100% PASS**, sẵn sàng đóng gói bàn giao APK Android Demo và bảo vệ đồ án.
