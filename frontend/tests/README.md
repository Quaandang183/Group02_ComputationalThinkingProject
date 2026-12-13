# TripWise Frontend — Automated QA & Test Suites

Thư mục `tests/` được tổ chức theo từng cột mốc tuần và khu vực lưu báo cáo nghiệm thu. Mọi script `.mjs` và `.py` đều tự động neo đường dẫn gốc về `frontend/`, có thể chạy trực tiếp từ thư mục `frontend/`.

## Cấu trúc thư mục

```text
tests/
├── README.md                              # Hướng dẫn chạy test (file này)
├── week1/                                 # Kiểm tra cấu trúc, assets, CSS, liên kết & audit Tuần 1
│   ├── audit_precheck.py
│   ├── audit_week1_final.mjs
│   ├── check_links.py
│   ├── check_screens_phase2.py
│   ├── dedup_css_links.py
│   ├── find_hash_links.py
│   ├── setup_assets.py
│   ├── setup_js_modules.py
│   ├── verify_images_paths.py
│   └── w1_checklist_audit.py
├── week2/                                 # Kiểm thử luồng Auth, Core AI Planning & toàn hệ thống Tuần 2
│   ├── audit_week2_full_system.mjs
│   ├── test_auth_flow_week2.mjs
│   ├── test_plan_flow_week2.mjs
│   ├── test_proposal_flow_week2.mjs
│   ├── test_apply_itinerary_home_week2.mjs
│   └── test_e2e_week2_full.mjs
├── week3/                                 # Kiểm thử Bản đồ, Gom nhóm QR, GPS Check-in, Smart Notice, Pháp lý & E2E Tuần 3
│   ├── test_week3_foundation.mjs
│   ├── test_map_week3.mjs
│   ├── test_group_invite_week3.mjs
│   ├── test_checkin_week3.mjs
│   ├── test_notice_week3.mjs
│   ├── test_legal_pages.mjs
│   └── test_e2e_week3_full.mjs
├── week4/                                 # Tổng kiểm thử E2E Tuần 1→4 (Finance, Account, Export PDF & 16-Screen Responsive Audit)
│   └── test_e2e_week4_full.mjs
└── reports/                               # Báo cáo Smoke Test & kết quả JSON nghiệm thu
    ├── smoke-test-week1.md
    ├── smoke-test-week2.md
    ├── smoke-test-week3.md
    ├── smoke-test-week4.md
    └── audit-results-week1.json
```

## Cách chạy kiểm thử (từ thư mục `frontend/`)

> Lưu ý: chạy `npm run build` (hoặc `npm.cmd run build` trên PowerShell) trước khi chạy các script E2E kiểm thử trên `dist/` / `vite preview`.

### Tuần 1 (Cấu trúc, Asset & Liên kết)
```powershell
python tests/week1/verify_images_paths.py
python tests/week1/check_links.py
python tests/week1/w1_checklist_audit.py
node tests/week1/audit_week1_final.mjs
```

### Tuần 2 (Auth & Core AI Planning)
```powershell
node tests/week2/test_e2e_week2_full.mjs
node tests/week2/audit_week2_full_system.mjs
```

### Tuần 3 (Map, Group QR, Check-in, Smart Notice, Edit/Explore & Pháp lý)
```powershell
node tests/week3/test_e2e_week3_full.mjs
node tests/week3/test_legal_pages.mjs
```

### Tuần 4 (Tổng duyệt E2E Tuần 1 → Tuần 4 & 48 Viewport Checks trên 16 Màn Hình)
```powershell
node tests/week4/test_e2e_week4_full.mjs
```
