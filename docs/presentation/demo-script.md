# Kịch bản Video Demo TripWise (05:00 / 300 giây)

> **Cấu trúc tệp:** Toàn bộ **Kịch bản Tiếng Việt** ở phần trên và **Kịch bản Tiếng Anh (Voiceover EN)** ở phần dưới. Mục **Thao tác trên video** trong cả hai phần đều viết ngắn gọn bằng **Tiếng Việt**.  
> **Khung quay chuẩn:** Mobile Viewport `393 × 852` (Chrome DevTools / điện thoại Android)  
> **Trạng thái mã nguồn đối chiếu:** Nhánh `frontend` (đã merge `main`, đầy đủ `my_style.html`, `reset_password.html`, `itinerary`, `budget`, `edit_plan`, `map`, `profile` và Backend FastAPI `/api/v1/trips/join/{invite_code}`).

---

## PHẦN 1: KỊCH BẢN TIẾNG VIỆT (TRÊN)

### 1.1 Chuẩn bị nhanh trước khi quay

#### Lệnh khởi chạy (Windows PowerShell)
- **Chạy Backend FastAPI (Real API Mode — khuyến nghị để demo đủ 2 tài khoản & AI thật):**
  ```powershell
  cd C:\Users\USER2\Group02_ComputationalThinkingProject\backend
  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
  ```
- **Chạy Frontend Vite:**
  ```powershell
  cd C:\Users\USER2\Group02_ComputationalThinkingProject\frontend
  npm run dev
  ```
  Mở `http://localhost:5173`, bật Chrome DevTools (`F12`) → Toggle Device Toolbar (`Ctrl+Shift+M`) → đặt kích thước **`393 × 852`**.
- **Lưu ý chế độ API:** Mặc định `frontend/src/js/core/config.js` ưu tiên `localStorage.getItem('tripwise_use_mock_api')`. Muốn chạy Real API với Backend: mở Console chạy `localStorage.setItem('tripwise_use_mock_api', 'false'); location.reload();`. Muốn chạy Mock độc lập: đặt `'true'`.

#### Dữ liệu nhập mẫu sẵn
- **Tài khoản 1 (Chủ chuyến đi — đăng ký mới hoặc đăng nhập):**
  - Họ và tên: `Minh Anh` | Email: `minhanh.demo@tripwise.vn` | Mật khẩu: `TripWise2026!`
  - *(Hoặc đăng nhập nhanh tài khoản sẵn trong Mock: `linh.nguyen@gmail.com` / `12345678`)*
- **Tài khoản 2 (Bạn đồng hành — dùng ở Cảnh 9 trên cửa sổ ẩn danh/thiết bị thứ 2 khi bật Backend):**
  - Họ và tên: `Gia Huy` | Email: `giahuy.demo@tripwise.vn` | Mật khẩu: `TripWise2026!`
- **Thông tin chuyến đi mẫu (Cảnh 3):**
  - Điểm xuất phát: `TP. Hồ Chí Minh` | Điểm đến: `Đà Lạt, Lâm Đồng`
  - Phương tiện đi lại: `Xe khách giường nằm` | Lưu trú: `Khách sạn` (1 phòng)
  - Thời gian: 3 ngày 2 đêm | Số người: 2 người lớn | Ngân sách: `3.000.000` VND/người
- **1 khoản chi mẫu (Cảnh 6):**
  - Tên khoản chi: `Cà phê Túi Mơ To` | Số tiền: `150.000` VND | Chia đều cho các thành viên nhóm.
- **Câu hỏi Chatbot AI (Cảnh 7):**
  1. `"Buổi tối ở Đà Lạt nên ăn món gì ấm bụng gần trung tâm?"`
  2. `"Nếu chiều mai trời mưa thì đổi sang điểm trong nhà nào?"`

### 1.2 Timeline tóm tắt (12 bước = 05:00)

| Bước | Mốc giờ | Thời lượng | Màn hình / Chức năng chính |
|---|---|---|---|
| 1 | `00:00–00:35` | 35s | Tạo tài khoản (`intro` → `register` → `my_style`) hoặc Đăng nhập (`login`) |
| 2 | `00:35–00:50` | 15s | Trang chủ (`home`): giới thiệu bố cục & tiện ích chính |
| 3 | `00:50–01:30` | 40s | Tạo chuyến đi (`plan` → `proposal` → `Áp dụng lịch trình`) |
| 4 | `01:30–02:10` | 40s | Lịch trình (`itinerary`) & Chi phí (`budget`) |
| 5 | `02:10–02:55` | 45s | Chỉnh sửa chuyến đi (`edit_plan`: `AI Tinh chỉnh` & `Tự chỉnh sửa`) |
| 6 | `02:55–03:15` | 20s | Thêm 1 khoản chi thực tế & xem `Chi tiết chia tiền` (`budget`) |
| 7 | `03:15–03:40` | 25s | Bật Chatbot `Trợ lý AI` ngay trên `budget`, hỏi 1–2 câu về chuyến đi |
| 8 | `03:40–04:00` | 20s | Bản đồ (`map`): lộ trình, marker, lọc ngày, định vị GPS & Google Maps |
| 9 | `04:00–04:20` | 20s | Chia sẻ nhóm (`+ Mời thành viên` QR/mã mời + tài khoản thứ 2 tham gia) |
| 10 | `04:20–04:35` | 15s | Nút Thông báo (chuông) & Địa điểm yêu thích (tim) trên Header |
| 11 | `04:35–04:45` | 10s | Xuất lịch sang Google Calendar (icon cuốn lịch) |
| 12 | `04:45–05:00` | 15s | Trang Cá nhân (`profile`): điểm nhanh các mục con & popup |

### 1.3 Kịch bản chi tiết từng cảnh (Tiếng Việt)

#### Cảnh 1 | `00:00–00:35` (35s) | `intro.html` → `register.html` → `my_style.html` *(hoặc `login.html`)*
- **Thao tác trên video:** Mở `intro.html` → bấm **`Bắt đầu ngay`** → nhập thông tin tại `register.html` & bấm **`Đăng ký tài khoản`** → sang `my_style.html` chọn `Thiên nhiên`, `Ẩm thực địa phương`, nhịp độ `Cân bằng`, ngân sách `1 – 2 triệu` → bấm **`Hoàn tất & Khám phá`**. *(Hoặc đăng nhập tại `login.html`).*
- **Lời thoại VI:**
  > Xin chào, đây là TripWise – trợ lý lập kế hoạch du lịch thông minh bằng AI. Để bắt đầu, mình tạo một tài khoản mới chỉ với họ tên, email và mật khẩu. Ngay sau khi đăng ký, TripWise mở bước cá nhân hóa gu du lịch. Mình chọn ít nhất hai phong cách yêu thích như Thiên nhiên và Ẩm thực địa phương, chọn nhịp độ Cân bằng và mức ngân sách 1 đến 2 triệu mỗi ngày. Bấm Hoàn tất & Khám phá, hệ thống sẽ ghi nhớ sở thích này cho mọi đề xuất sau đó.

#### Cảnh 2 | `00:35–00:50` (15s) | `home.html`
- **Thao tác trên video:** Chỉ Header chào tên, thanh tìm kiếm & banner **`Lập kế hoạch chuyến đi ↗`** → cuộn xem **Chuyến đi sắp tới**, ô **`Nhập mã mời nhóm`**, **Điểm đến phổ biến** và thanh điều hướng dưới.
- **Lời thoại VI:**
  > Đây là Trang chủ của TripWise. Phía trên có lời chào cá nhân hóa, thanh tìm kiếm điểm đến và nút tạo hành trình mới. Kéo xuống là thẻ chuyến đi sắp tới, ô nhập mã mời nhóm từ bạn bè và các điểm đến phổ biến để khám phá nhanh.

#### Cảnh 3 | `00:50–01:30` (40s) | `plan.html` → `proposal.html` → `itinerary.html`
- **Thao tác trên video:** Bấm **`Lập kế hoạch chuyến đi`** → chọn `TP. Hồ Chí Minh`, `Đà Lạt, Lâm Đồng`, `Xe khách giường nằm`, `Khách sạn`, 2 người, `3.000.000` VND/người → gửi tạo → lướt `proposal.html` → bấm **`Áp dụng lịch trình`**.
- **Lời thoại VI:**
  > Bây giờ mình tạo một chuyến đi Đà Lạt 3 ngày 2 đêm. Mình chọn điểm xuất phát từ TP. Hồ Chí Minh, phương tiện là xe khách giường nằm, lưu trú khách sạn, 2 người lớn với ngân sách 3 triệu mỗi người. Sau khi gửi yêu cầu, AI sẽ phân tích và trả về bản đề xuất hoàn chỉnh theo từng ngày, kèm khung giờ hợp lý và chi phí ước tính. Khi thấy ưng ý, mình chỉ cần bấm Áp dụng lịch trình để đưa vào hành trình chính thức.

#### Cảnh 4 | `01:30–02:10` (40s) | `itinerary.html` → `budget.html`
- **Thao tác trên video:** Trên `itinerary.html`, chỉ dải ngày, thẻ địa điểm (giờ mở–đóng cửa, giá vé, **`Chỉ đường ↗`**), hộp **Smart Notice** & **Checklist** thu gọn → chuyển tab **`Chi phí`** xem thẻ ngân sách & biểu đồ Donut 6 nhóm.
- **Lời thoại VI:**
  > Trong trang Lịch trình, mỗi điểm dừng hiển thị rõ khung giờ, thời gian di chuyển, giờ mở cửa, giá vé và liên kết Chỉ đường. Phía dưới có Smart Notice cảnh báo thời tiết để đổi phương án kịp thời và Checklist đồ dùng mặc định thu gọn rất gọn mắt. Chuyển sang tab Chi phí, TripWise tự động phân bổ ngân sách thành 6 nhóm chi qua biểu đồ trực quan, giúp cả nhóm theo dõi dự toán và thực chi trong cùng một màn hình.

#### Cảnh 5 | `02:10–02:55` (45s) | `itinerary.html` → `edit_plan.html`
- **Thao tác trên video:** Bấm **`Tự chỉnh sửa`** từ `itinerary.html` → mở tab **`AI Tinh chỉnh`**, chọn hạng mục + tag góp ý và gửi tạo lại → chuyển tab **`Tự chỉnh sửa`**, đổi thứ tự/xóa điểm & bấm **Lưu thay đổi**.
- **Lời thoại VI:**
  > Nếu muốn thay đổi kế hoạch, TripWise hỗ trợ đủ hai cách. Cách thứ nhất là AI Tinh chỉnh: mình chỉ cần chọn hạng mục chưa ưng như khách sạn hay điểm chụp ảnh, chạm vào các thẻ lý do như giá hơi cao hoặc xa trung tâm, rồi để AI tự tối ưu lại lịch trình. Cách thứ hai là Tự chỉnh sửa thủ công: mình có thể tự đổi thứ tự điểm đến, xóa điểm không đi hoặc thêm địa điểm mới từ danh sách gợi ý rồi lưu lại ngay lập tức.

#### Cảnh 6 | `02:55–03:15` (20s) | `budget.html`
- **Thao tác trên video:** Ở mục **Chi tiêu thực tế**, bấm **`+`** mở **`Thêm khoản chi mới`** → nhập `Cà phê Túi Mơ To`, `150.000`, bấm **`+ Ghi nhận khoản chi`** → bấm **`⋯`** mở **`Chi tiết chia tiền`** và chỉ nút **`Đánh dấu đã trả`**.
- **Lời thoại VI:**
  > Khi phát sinh chi tiêu thực tế, mình bấm dấu cộng để mở popup Thêm khoản chi mới. Nhập Cà phê Túi Mơ To 150 nghìn, chọn người trả và người tham gia, hệ thống tự tính ngay mức chia cho từng thành viên. Mở Chi tiết chia tiền, mọi người biết rõ ai cần trả ai bao nhiêu và có thể đánh dấu đã trả ngay.

#### Cảnh 7 | `03:15–03:40` (25s) | Chatbot `Trợ lý AI`
- **Thao tác trên video:** Bấm nút nổi **`Trợ lý AI`** góc dưới phải ngay trên `budget.html` → hỏi câu 1 về quán ăn tối → nhận phản hồi → hỏi tiếp câu 2 về điểm trú mưa rồi đóng khung chat.
- **Lời thoại VI:**
  > Ngay trong trang Chi phí, Lịch trình và Trang chủ đều có nút Trợ lý AI. Mình có thể mở nhanh để hỏi trực tiếp về chuyến đi hiện tại, ví dụ tối nay ăn gì gần trung tâm hay phương án trong nhà khi trời mưa. Trợ lý AI hiểu sẵn ngữ cảnh điểm đến và trả lời ngay trong vài giây.

#### Cảnh 8 | `03:40–04:00` (20s) | `map.html`
- **Thao tác trên video:** Bấm tab **`Bản đồ`** → chỉ marker & lộ trình trên bản đồ Leaflet → lọc **`Ngày 1`** / **`Ngày 2`** → bấm **Định vị** đo khoảng cách GPS → chỉ nút **`Mở trong Google Maps`**.
- **Lời thoại VI:**
  > Chuyển sang Bản đồ, toàn bộ điểm dừng được đánh số và nối thành lộ trình trực quan theo từng ngày. Mình có thể lọc nhanh Ngày 1, Ngày 2, chạm nút Định vị GPS để xem khoảng cách thực tế tới điểm đến, và bấm Mở trong Google Maps để dẫn đường ngay khi di chuyển.

#### Cảnh 9 | `04:00–04:20` (20s) | `itinerary.html` / `home.html` — Chia sẻ nhóm
- **Thao tác trên video:** Bấm **`+ Mời thành viên`** hiện **QR code** & mã mời → sang tài khoản 2 ở cửa sổ ẩn danh (`home.html`), bấm **`Nhập mã mời nhóm`**, dán mã & xác nhận đồng bộ nhóm. *(Nếu quay Mock Mode: trình bày QR/mã mời rồi mở ô **`Nhập mã mời nhóm`** minh họa).*
- **Lời thoại VI:**
  > Để đi cùng bạn bè, mình bấm Mời thành viên để tạo ngay mã QR và mã mời ngắn. Ở tài khoản thứ hai, bạn mình chỉ cần vào Trang chủ, bấm Nhập mã mời nhóm và nhập mã này là cả hai cùng xem chung một lịch trình, cùng theo dõi ngân sách và chia tiền đồng bộ.

#### Cảnh 10 | `04:20–04:35` (15s) | Header trên `home.html` / `itinerary.html`
- **Thao tác trên video:** Bấm icon **Chuông** xem popup **Thông báo** (Smart Notice) rồi đóng → bấm icon **Trái tim** xem **`Địa điểm yêu thích`**, lọc danh mục & nút **`Thêm vào lịch trình →`** rồi đóng.
- **Lời thoại VI:**
  > Ở góc trên bên phải có hai tiện ích nhanh. Nút Chuông mở trung tâm Thông báo thông minh về thời tiết và lộ trình để xử lý kịp thời. Nút Trái tim mở danh sách Địa điểm yêu thích đã lưu, có thể lọc theo danh mục và thêm thẳng vào lịch trình.

#### Cảnh 11 | `04:35–04:45` (10s) | `itinerary.html` — Xuất Google Calendar
- **Thao tác trên video:** Về `itinerary.html`, bấm **icon cuốn lịch** góc phải tiêu đề → bấm **`Thêm toàn bộ lịch trình vào Google Calendar`** để tải tệp `.ics`.
- **Lời thoại VI:**
  > Để không bỏ lỡ giờ di chuyển, mình bấm vào biểu tượng cuốn lịch trên trang Lịch trình và chọn Thêm toàn bộ lịch trình vào Google Calendar. TripWise xuất ngay tệp lịch `.ics` chuẩn múi giờ Việt Nam kèm nhắc hẹn tự động.

#### Cảnh 12 | `04:45–05:00` (15s) | `profile.html`
- **Thao tác trên video:** Bấm tab **`Cá nhân`** → chỉ thẻ **Hộ chiếu du lịch** → bấm nhanh **`Gu du lịch của tôi`**, **`Lịch sử chuyến đi`**, **`Hồ sơ cá nhân`** (sửa hồ sơ / đổi mật khẩu / `Xóa tài khoản`), **`Ngôn ngữ & Tiền tệ`** và **`Đăng xuất`**.
- **Lời thoại VI:**
  > Cuối cùng là mục Cá nhân với thẻ Hộ chiếu du lịch tổng hợp toàn bộ hành trình. Tại đây bạn có thể cập nhật lại Gu du lịch của tôi bất cứ lúc nào, xem Lịch sử chuyến đi, Địa điểm yêu thích, quản lý Hồ sơ cá nhân, đổi mật khẩu, cài đặt Ngôn ngữ & Tiền tệ hoặc Đăng xuất an toàn. Cảm ơn bạn đã theo dõi TripWise!

### 1.4 Mẹo dự phòng ngắn khi quay
- **Nếu AI Backend phản hồi chậm hoặc chạm giới hạn rate-limit (`429`):** Giữ sẵn 1 chuyến đi đã tạo hoặc chuyển nhanh sang Mock Mode trong Console (`localStorage.setItem('tripwise_use_mock_api', 'true'); location.reload();`) để đảm bảo nhịp quay mượt trong đúng 5 phút.
- **Reset sạch dữ liệu để quay lại từ đầu:** Bấm **Đăng xuất** ở `profile.html` (ứng dụng tự xóa sạch cache chuyến đi, nhóm, chi tiêu, checklist của tài khoản cũ mà vẫn giữ `tripwise_api_base_url`), hoặc chạy `localStorage.clear(); sessionStorage.clear(); location.reload();` rồi mở lại `intro.html`.

---

## PHẦN 2: ENGLISH SCRIPT / KỊCH BẢN TIẾNG ANH (DƯỚI)

*(Lưu ý: phần **Thao tác trên video** được giữ bằng **Tiếng Việt** để khớp trực tiếp giao diện ứng dụng và thao tác quay phim.)*

#### Scene 1 | `00:00–00:35` (35s) | `intro.html` → `register.html` → `my_style.html` *(hoặc `login.html`)*
- **Thao tác trên video:** Mở `intro.html` → bấm **`Bắt đầu ngay`** → nhập thông tin tại `register.html` & bấm **`Đăng ký tài khoản`** → sang `my_style.html` chọn `Thiên nhiên`, `Ẩm thực địa phương`, nhịp độ `Cân bằng`, ngân sách `1 – 2 triệu` → bấm **`Hoàn tất & Khám phá`**. *(Hoặc đăng nhập tại `login.html`).*
- **Voiceover EN:**
  > Hello, welcome to TripWise, an AI-powered smart travel planner. First, I sign up with my name, email, and password. Right after registration, TripWise opens the travel style onboarding screen. I pick at least two favorite styles—Nature and Local Food—choose a Balanced pace, and select a 1 to 2 million VND daily budget. Tapping Finish & Explore saves my preferences so AI recommendations match my taste from the start.

#### Scene 2 | `00:35–00:50` (15s) | `home.html`
- **Thao tác trên video:** Chỉ Header chào tên, thanh tìm kiếm & banner **`Lập kế hoạch chuyến đi ↗`** → cuộn xem **Chuyến đi sắp tới**, ô **`Nhập mã mời nhóm`**, **Điểm đến phổ biến** và thanh điều hướng dưới.
- **Voiceover EN:**
  > Here is the TripWise Home screen. At the top, we have a personalized greeting, destination search bar, and a quick button to plan a new trip. Scrolling down shows the upcoming trip card, a group invite code box, and popular destinations to explore.

#### Scene 3 | `00:50–01:30` (40s) | `plan.html` → `proposal.html` → `itinerary.html`
- **Thao tác trên video:** Bấm **`Lập kế hoạch chuyến đi`** → chọn `TP. Hồ Chí Minh`, `Đà Lạt, Lâm Đồng`, `Xe khách giường nằm`, `Khách sạn`, 2 người, `3.000.000` VND/người → gửi tạo → lướt `proposal.html` → bấm **`Áp dụng lịch trình`**.
- **Voiceover EN:**
  > Now let's create a 3-day, 2-night trip to Da Lat. I select Ho Chi Minh City as the origin, sleeper bus for transport, hotel stay, two adults, and a 3-million-VND budget per person. Once submitted, the AI generates a full day-by-day proposal with realistic time slots and estimated costs. When everything looks great, I tap Apply Itinerary to activate the trip.

#### Scene 4 | `01:30–02:10` (40s) | `itinerary.html` → `budget.html`
- **Thao tác trên video:** Trên `itinerary.html`, chỉ dải ngày, thẻ địa điểm (giờ mở–đóng cửa, giá vé, **`Chỉ đường ↗`**), hộp **Smart Notice** & **Checklist** thu gọn → chuyển tab **`Chi phí`** xem thẻ ngân sách & biểu đồ Donut 6 nhóm.
- **Voiceover EN:**
  > On the Itinerary screen, each stop clearly shows its time slot, travel duration, opening hours, ticket price, and a Directions link. Below that, Smart Notice alerts us to weather changes with backup options, alongside a collapsible packing Checklist. Switching to the Budget tab, TripWise visualizes the estimated budget across six categories in a donut chart, keeping planned and actual spending in one place.

#### Scene 5 | `02:10–02:55` (45s) | `itinerary.html` → `edit_plan.html`
- **Thao tác trên video:** Bấm **`Tự chỉnh sửa`** từ `itinerary.html` → mở tab **`AI Tinh chỉnh`**, chọn hạng mục + tag góp ý và gửi tạo lại → chuyển tab **`Tự chỉnh sửa`**, đổi thứ tự/xóa điểm & bấm **Lưu thay đổi**.
- **Voiceover EN:**
  > If plans change, TripWise gives you two flexible editing modes. First is AI Refine: simply pick what you want to change—such as hotel or photo spots—tap quick feedback tags like too pricey or far from center, and let the AI rebuild the plan. Second is Manual Edit: you can reorder stops, remove an activity, or add new places from suggestions, then save your updates right away.

#### Scene 6 | `02:55–03:15` (20s) | `budget.html`
- **Thao tác trên video:** Ở mục **Chi tiêu thực tế**, bấm **`+`** mở **`Thêm khoản chi mới`** → nhập `Cà phê Túi Mơ To`, `150.000`, bấm **`+ Ghi nhận khoản chi`** → bấm **`⋯`** mở **`Chi tiết chia tiền`** và chỉ nút **`Đánh dấu đã trả`**.
- **Voiceover EN:**
  > When spending happens on the trip, I tap the plus button to add an expense. I enter Tui Mo To Coffee for 150,000 VND, pick the payer and participants, and TripWise calculates each person's exact share. In Split Details, everyone sees the simplified balances and can mark debts as settled.

#### Scene 7 | `03:15–03:40` (25s) | `budget.html` *(hoặc `itinerary.html` / `home.html`)* — Chatbot `Trợ lý AI`
- **Thao tác trên video:** Bấm nút nổi **`Trợ lý AI`** góc dưới phải ngay trên `budget.html` → hỏi câu 1 về quán ăn tối → nhận phản hồi → hỏi tiếp câu 2 về điểm trú mưa rồi đóng khung chat.
- **Voiceover EN:**
  > Right inside Budget, Itinerary, and Home, we have the AI Assistant button. I can open it anytime to ask context-aware questions about my trip, like where to get warm dinner near downtown or indoor backups if it rains. The assistant knows my destination and replies in seconds.

#### Scene 8 | `03:40–04:00` (20s) | `map.html`
- **Thao tác trên video:** Bấm tab **`Bản đồ`** → chỉ marker & lộ trình trên bản đồ Leaflet → lọc **`Ngày 1`** / **`Ngày 2`** → bấm **Định vị** đo khoảng cách GPS → chỉ nút **`Mở trong Google Maps`**.
- **Voiceover EN:**
  > Switching to the Map tab, every stop is numbered and connected as a visual route. I can filter by Day 1 or Day 2, tap the GPS Locate button to check my real distance to the next stop, and open Google Maps with one tap for turn-by-turn navigation.

#### Scene 9 | `04:00–04:20` (20s) | `itinerary.html` / `home.html` — Chia sẻ nhóm
- **Thao tác trên video:** Bấm **`+ Mời thành viên`** hiện **QR code** & mã mời → sang tài khoản 2 ở cửa sổ ẩn danh (`home.html`), bấm **`Nhập mã mời nhóm`**, dán mã & xác nhận đồng bộ nhóm. *(Nếu quay Mock Mode: trình bày QR/mã mời rồi mở ô **`Nhập mã mời nhóm`** minh họa).*
- **Voiceover EN:**
  > To travel with friends, I tap Invite Members to generate a QR code and short invite code. On a second account, my friend opens Home, taps Join with Invite Code, and enters the code—instantly syncing the shared itinerary, budget, and group expenses.

#### Scene 10 | `04:20–04:35` (15s) | Header trên `home.html` / `itinerary.html`
- **Thao tác trên video:** Bấm icon **Chuông** xem popup **Thông báo** (Smart Notice) rồi đóng → bấm icon **Trái tim** xem **`Địa điểm yêu thích`**, lọc danh mục & nút **`Thêm vào lịch trình →`** rồi đóng.
- **Voiceover EN:**
  > In the top-right header, there are two quick shortcuts. The Bell icon opens Smart Notice alerts for weather and route updates. Right next to it, the Heart icon opens Favorite Places, where you can filter by category and add spots straight into your itinerary.

#### Scene 11 | `04:35–04:45` (10s) | `itinerary.html` — Xuất Google Calendar
- **Thao tác trên video:** Về `itinerary.html`, bấm **icon cuốn lịch** góc phải tiêu đề → bấm **`Thêm toàn bộ lịch trình vào Google Calendar`** để tải tệp `.ics`.
- **Voiceover EN:**
  > So we never miss a stop, I tap the calendar icon on the Itinerary screen and choose Add full itinerary to Google Calendar. TripWise exports a standard `.ics` calendar file in Vietnam time with automatic reminders.

#### Scene 12 | `04:45–05:00` (15s) | `profile.html`
- **Thao tác trên video:** Bấm tab **`Cá nhân`** → chỉ thẻ **Hộ chiếu du lịch** → bấm nhanh **`Gu du lịch của tôi`**, **`Lịch sử chuyến đi`**, **`Hồ sơ cá nhân`** (sửa hồ sơ / đổi mật khẩu / `Xóa tài khoản`), **`Ngôn ngữ & Tiền tệ`** và **`Đăng xuất`**.
- **Voiceover EN:**
  > Finally, the Profile tab features your Travel Passport summary. Here you can update My Travel Style anytime, browse Trip History and Favorite Places, manage Personal Profile and password settings, switch Language & Currency, or log out safely. Thanks for watching TripWise!
