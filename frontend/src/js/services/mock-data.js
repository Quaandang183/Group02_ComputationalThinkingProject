/**
 * // Đường dẫn: frontend/src/js/services/mock-data.js
 * TripWise - Standardized Mock Data (100% khớp schema docs/api-contract-frontend.md)
 * Phục vụ chạy & demo độc lập toàn bộ luồng Auth + Core AI Planning Tuần 2
 * (Generate -> Preview -> Re-plan Feedback -> Apply -> Itinerary) khi Backend chưa bật.
 */

export const MOCK_USER = {
  user_id: 'usr_01JTRIPWISE001',
  email: 'linh.nguyen@tripwise.vn',
  full_name: 'Linh Nguyễn',
  avatar_url: '../../images/avatars/avatar.png',
  created_at: '2026-11-27T08:00:00+07:00',
  preferences: {
    travel_styles: ['Thiên nhiên', 'Cà phê chill', 'Ẩm thực bản địa', 'Văn hóa'],
    pace: 'moderate',
    budget_tier: 'mid_range',
    dietary_notes: 'Thích đặc sản địa phương, ít ăn cay'
  },
  stats: {
    total_trips: 3,
    active_trips: 1,
    saved_places: 12
  }
};

export const MOCK_AUTH_RESPONSE = {
  access_token: 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.mock_tripwise_jwt_token_week2',
  token_type: 'bearer',
  expires_in: 86400,
  user: MOCK_USER
};

export const MOCK_GENERATED_TRIP_DRAFT = {
  trip_id: 'trip_dalat_20261024_01',
  status: 'DRAFT',
  revision: 1,
  title: 'Trốn phố về rừng Đà Lạt',
  destination: 'Đà Lạt, Lâm Đồng',
  cover_image_url: '../../images/destinations/dest_dalat.png',
  start_date: '2026-10-24',
  end_date: '2026-10-26',
  num_people: 2,
  travel_style: ['Cà phê chill', 'Thiên nhiên', 'Ẩm thực bản địa', 'Văn hóa'],
  preferences: ['Tránh nơi quá đông', 'Ưu tiên ngắm hoàng hôn'],
  notes: 'Không dậy quá sớm trước 7h30, ưu tiên homestay có view đồi thông',
  match_score: 91,
  applied_at: null,
  budget_summary: {
    currency: 'VND',
    total_budget: 6000000,
    total_estimated: 5580000,
    remaining_budget: 420000,
    per_person_estimated: 2790000,
    categories: [
      {
        key: 'accommodation',
        label: 'Lưu trú',
        allocated: 2000000,
        estimated: 1900000,
        percentage: 34
      },
      {
        key: 'food',
        label: 'Ăn uống',
        allocated: 1500000,
        estimated: 1420000,
        percentage: 25
      },
      {
        key: 'tickets',
        label: 'Vé tham quan',
        allocated: 600000,
        estimated: 540000,
        percentage: 10
      },
      {
        key: 'transport',
        label: 'Di chuyển',
        allocated: 800000,
        estimated: 760000,
        percentage: 14
      },
      {
        key: 'shopping_cafe',
        label: 'Mua sắm/Cà phê',
        allocated: 600000,
        estimated: 560000,
        percentage: 10
      },
      {
        key: 'contingency',
        label: 'Dự phòng',
        allocated: 500000,
        estimated: 400000,
        percentage: 7
      }
    ]
  },
  feasibility_warnings: [
    {
      warning_id: 'warn_01',
      type: 'WEATHER',
      severity: 'MEDIUM',
      day_number: 1,
      item_id: 'item_d1_03',
      title: 'Khả năng mưa rào nhẹ sau 15:00',
      message: 'Dự báo chiều Ngày 1 khu vực Hồ Xuân Hương có 65% xác suất mưa rào nhẹ.',
      suggestion: 'Nên mang áo khoác chống nước hoặc đổi sang điểm tham quan trong nhà có mái che.'
    },
    {
      warning_id: 'warn_02',
      type: 'OPENING_HOURS',
      severity: 'LOW',
      day_number: 1,
      item_id: 'item_d1_01',
      title: 'Lưu ý giờ đóng cửa buổi trưa',
      message: 'Dinh III Bảo Đại tạm ngưng bán vé từ 11:30 đến 13:30.',
      suggestion: 'Nên có mặt trước 09:00 để tham quan trọn vẹn khuôn viên.'
    }
  ],
  checklist: [
    {
      checklist_id: 'chk_01',
      category: 'Thời tiết',
      label: 'Áo khoác giữ ấm & ô gấp gọn',
      reason: 'Nhiệt độ tối Đà Lạt xuống 15°C và chiều Ngày 1 có mưa rào nhẹ.',
      checked: false
    },
    {
      checklist_id: 'chk_02',
      category: 'Trang phục',
      label: 'Giày thể thao chống trượt',
      reason: 'Phù hợp đi bộ khu vực Thác Datanla và đồi thông có sương ẩm.',
      checked: false
    },
    {
      checklist_id: 'chk_03',
      category: 'Giấy tờ',
      label: 'CCCD & Bằng lái xe máy',
      reason: 'Cần thiết khi nhận phòng homestay và thuê xe máy di chuyển.',
      checked: false
    },
    {
      checklist_id: 'chk_04',
      category: 'Thiết bị',
      label: 'Sạc dự phòng 10.000mAh',
      reason: 'Đảm bảo pin cho bản đồ GPS và chụp ảnh cả ngày.',
      checked: false
    }
  ],
  rejection_reason_chips: [
    'Phòng chưa đủ rộng',
    'Không gian chưa chill',
    'Quá đông đúc',
    'Di chuyển hơi dày',
    'Chi phí hơi sát ngân sách',
    'Muốn thêm điểm văn hóa địa phương'
  ],
  days: [
    {
      day_number: 1,
      date: '2026-10-24',
      theme: 'Di sản kiến trúc & Ẩm thực phố núi',
      weather_forecast: {
        condition: 'Nắng nhẹ, có mưa rào sau 15:00',
        icon: 'rain_light',
        temp_min_c: 15,
        temp_max_c: 24,
        rain_probability: 65
      },
      items: [
        {
          item_id: 'item_d1_01',
          start_time: '08:30',
          end_time: '10:30',
          place_id: 'plc_dinh_3_bao_dai',
          place_name: 'Dinh III Bảo Đại',
          category: 'tickets',
          address: '1 Triệu Việt Vương, Phường 4, TP. Đà Lạt',
          estimated_cost: 80000,
          duration_minutes: 120,
          travel_time_minutes: 15,
          cultural_note: 'Biệt điện mùa hè của vị hoàng đế cuối cùng triều Nguyễn, mang đậm phong cách kiến trúc Art Deco Pháp thập niên 1930.',
          image_url: '../../images/destinations/dinh_iii_bao_dai.png',
          latitude: 11.9304,
          longitude: 108.4297
        },
        {
          item_id: 'item_d1_02',
          start_time: '11:30',
          end_time: '13:00',
          place_id: 'plc_lau_ga_tao_ngo',
          place_name: 'Lẩu gà lá é Tao Ngộ',
          category: 'food',
          address: '5 Đường 3/4, Phường 3, TP. Đà Lạt',
          estimated_cost: 320000,
          duration_minutes: 90,
          travel_time_minutes: 12,
          cultural_note: 'Món đặc sản kết hợp vị ngọt gà ta với mùi thơm the nhẹ của lá é Phú Yên, rất hợp tiết trời se lạnh cao nguyên.',
          image_url: '../../images/destinations/lau_ga_la_e.png',
          latitude: 11.9331,
          longitude: 108.4455
        },
        {
          item_id: 'item_d1_03',
          start_time: '14:30',
          end_time: '16:30',
          place_id: 'plc_ho_xuan_huong',
          place_name: 'Dạo quanh Hồ Xuân Hương & Cà phê ven hồ',
          category: 'shopping_cafe',
          address: 'Đường Trần Quốc Toản, Phường 1, TP. Đà Lạt',
          estimated_cost: 160000,
          duration_minutes: 120,
          travel_time_minutes: 10,
          cultural_note: 'Trái tim xanh giữa lòng thành phố sương mù, hình thành từ năm 1919 và gắn liền với nhịp sống chậm của người Đà Lạt.',
          image_url: '../../images/destinations/ho_xuan_huong.png',
          latitude: 11.9404,
          longitude: 108.4446
        }
      ]
    },
    {
      day_number: 2,
      date: '2026-10-25',
      theme: 'Thiên nhiên rừng thông & Kiến trúc tâm linh',
      weather_forecast: {
        condition: 'Trời mát, nhiều mây sáng sớm',
        icon: 'partly_cloudy',
        temp_min_c: 14,
        temp_max_c: 22,
        rain_probability: 20
      },
      items: [
        {
          item_id: 'item_d2_01',
          start_time: '08:00',
          end_time: '10:30',
          place_id: 'plc_thac_datanla',
          place_name: 'Khu du lịch Thác Datanla',
          category: 'tickets',
          address: 'QL20 Đèo Prenn, Phường 3, TP. Đà Lạt',
          estimated_cost: 260000,
          duration_minutes: 150,
          travel_time_minutes: 20,
          cultural_note: 'Ngọn thác bắt nguồn từ thượng nguồn suối Tiên với truyền thuyết gắn liền với người K’Ho bản địa.',
          image_url: '../../images/destinations/thac_datanla.jpg',
          latitude: 11.9032,
          longitude: 108.4496
        },
        {
          item_id: 'item_d2_02',
          start_time: '11:30',
          end_time: '13:00',
          place_id: 'plc_banh_uot_long_ga',
          place_name: 'Bánh ướt lòng gà Trang',
          category: 'food',
          address: '15F Tăng Bạt Hổ, Phường 1, TP. Đà Lạt',
          estimated_cost: 140000,
          duration_minutes: 90,
          travel_time_minutes: 15,
          cultural_note: 'Món ăn sáng và trưa biểu tượng của Đà Lạt, kết hợp bánh ướt nóng dẻo cùng thịt gà xé phay và nước mắm chua ngọt.',
          image_url: '../../images/destinations/banh-uot-long-ga.jpg',
          latitude: 11.9438,
          longitude: 108.4368
        },
        {
          item_id: 'item_d2_03',
          start_time: '14:30',
          end_time: '16:30',
          place_id: 'plc_chua_linh_phuoc',
          place_name: 'Chùa Linh Phước (Chùa Ve Chai)',
          category: 'tickets',
          address: '120 Tự Phước, Trại Mát, Phường 11, TP. Đà Lạt',
          estimated_cost: 0,
          duration_minutes: 120,
          travel_time_minutes: 22,
          cultural_note: 'Công trình khảm sành sứ độc đáo nổi tiếng với tượng rồng dài 49m làm từ 12.000 vỏ chai bia và đại hồng chung lớn nhất Tây Nguyên.',
          image_url: '../../images/destinations/chua_linh_phuoc.jpg',
          latitude: 11.9445,
          longitude: 108.4998
        }
      ]
    },
    {
      day_number: 3,
      date: '2026-10-26',
      theme: 'Đồi thông yên bình & Đặc sản mang về',
      weather_forecast: {
        condition: 'Nắng ấm dịu nhẹ cả ngày',
        icon: 'sunny',
        temp_min_c: 15,
        temp_max_c: 23,
        rain_probability: 10
      },
      items: [
        {
          item_id: 'item_d3_01',
          start_time: '07:45',
          end_time: '10:00',
          place_id: 'plc_doi_da_phu',
          place_name: 'Đồi thông Đa Phú & Cắm trại nhẹ buổi sáng',
          category: 'nature',
          address: 'Phường 7, TP. Đà Lạt',
          estimated_cost: 120000,
          duration_minutes: 135,
          travel_time_minutes: 25,
          cultural_note: 'Không gian đồi thông thoáng đãng nhìn toàn cảnh thung lũng sương sớm, phù hợp nạp năng lượng nhẹ nhàng trước khi về.',
          image_url: '../../images/destinations/doi_da_phu.jpg',
          latitude: 11.9951,
          longitude: 108.4142
        },
        {
          item_id: 'item_d3_02',
          start_time: '11:00',
          end_time: '13:00',
          place_id: 'plc_cho_dalat',
          place_name: 'Chợ Đà Lạt & Mua đặc sản Trà Atiso, Mứt dâu',
          category: 'shopping_cafe',
          address: 'Đường Nguyễn Thị Minh Khai, Phường 1, TP. Đà Lạt',
          estimated_cost: 400000,
          duration_minutes: 120,
          travel_time_minutes: 18,
          cultural_note: 'Khu chợ trung tâm xây dựng từ năm 1958, nơi hội tụ nông sản ôn đới đặc trưng của cao nguyên Lâm Viên.',
          image_url: '../../images/destinations/cho_da_lat.jpg',
          latitude: 11.9421,
          longitude: 108.4375
        }
      ]
    }
  ]
};

export const MOCK_REPLANNED_TRIP_DRAFT = {
  ...MOCK_GENERATED_TRIP_DRAFT,
  status: 'DRAFT',
  revision: 2,
  title: 'Trốn phố về rừng Đà Lạt',
  match_score: 96,
  replan_summary: 'Đã thay Hồ Xuân Hương bằng Ga Đà Lạt & Bảo tàng Lâm Đồng (có mái che, yên tĩnh), đồng thời đổi Thác Datanla sang Tiệm Cà Phê Túi Mơ To ngắm thung lũng chill hơn.',
  applied_at: null,
  budget_summary: {
    currency: 'VND',
    total_budget: 6000000,
    total_estimated: 5460000,
    remaining_budget: 540000,
    per_person_estimated: 2730000,
    categories: [
      {
        key: 'accommodation',
        label: 'Lưu trú',
        allocated: 2000000,
        estimated: 1900000,
        percentage: 35
      },
      {
        key: 'food',
        label: 'Ăn uống',
        allocated: 1500000,
        estimated: 1420000,
        percentage: 26
      },
      {
        key: 'tickets',
        label: 'Vé tham quan',
        allocated: 600000,
        estimated: 420000,
        percentage: 8
      },
      {
        key: 'transport',
        label: 'Di chuyển',
        allocated: 800000,
        estimated: 720000,
        percentage: 13
      },
      {
        key: 'shopping_cafe',
        label: 'Mua sắm/Cà phê',
        allocated: 600000,
        estimated: 600000,
        percentage: 11
      },
      {
        key: 'contingency',
        label: 'Dự phòng',
        allocated: 500000,
        estimated: 400000,
        percentage: 7
      }
    ]
  },
  feasibility_warnings: [
    {
      warning_id: 'warn_replan_01',
      type: 'OPENING_HOURS',
      severity: 'LOW',
      day_number: 1,
      item_id: 'item_d1_03_v2',
      title: 'Tối ưu tốt thời tiết mưa chiều Ngày 1',
      message: 'Ga Đà Lạt và khu vực nhà ga cổ có mái che hoàn toàn, không bị ảnh hưởng bởi mưa rào sau 15:00.',
      suggestion: 'Nếu muốn đi tàu cổ Trại Mát, nên mua vé trước 15 phút tại quầy ga.'
    }
  ],
  days: [
    {
      ...MOCK_GENERATED_TRIP_DRAFT.days[0],
      theme: 'Di sản kiến trúc Pháp & Ga cổ trú mưa chill',
      items: [
        MOCK_GENERATED_TRIP_DRAFT.days[0].items[0],
        MOCK_GENERATED_TRIP_DRAFT.days[0].items[1],
        {
          item_id: 'item_d1_03_v2',
          start_time: '14:30',
          end_time: '16:30',
          place_id: 'plc_ga_dalat',
          place_name: 'Ga Đà Lạt & Tuyến tàu cổ Trại Mát',
          category: 'tickets',
          address: '1 Quang Trung, Phường 10, TP. Đà Lạt',
          estimated_cost: 100000,
          duration_minutes: 120,
          travel_time_minutes: 10,
          cultural_note: 'Nhà ga xe lửa cổ nhất Đông Dương (1938) với 3 mái chóp mô phỏng đỉnh núi Langbiang và đầu máy hơi nước lịch sử.',
          image_url: '../../images/destinations/ga_dalat.png',
          latitude: 11.9415,
          longitude: 108.4547
        }
      ]
    },
    {
      ...MOCK_GENERATED_TRIP_DRAFT.days[1],
      theme: 'Văn hóa Cung Nam Phương & Hoàng hôn Túi Mơ To',
      items: [
        {
          item_id: 'item_d2_01_v2',
          start_time: '08:30',
          end_time: '10:30',
          place_id: 'plc_bao_tang_lam_dong',
          place_name: 'Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu',
          category: 'tickets',
          address: '4 Hùng Vương, Phường 10, TP. Đà Lạt',
          estimated_cost: 60000,
          duration_minutes: 120,
          travel_time_minutes: 12,
          cultural_note: 'Lưu giữ hơn 15.000 hiện vật văn hóa các dân tộc Tây Nguyên và dinh thự thanh lịch của Nam Phương Hoàng Hậu.',
          image_url: '../../images/destinations/bao_tang_lam_dong.png',
          latitude: 11.9462,
          longitude: 108.4593
        },
        MOCK_GENERATED_TRIP_DRAFT.days[1].items[1],
        {
          item_id: 'item_d2_03_v2',
          start_time: '15:30',
          end_time: '18:00',
          place_id: 'plc_tui_mo_to',
          place_name: 'Tiệm Cà Phê Túi Mơ To (Ngắm hoàng hôn)',
          category: 'shopping_cafe',
          address: 'Hẻm 31 Sào Nam, Phường 11, TP. Đà Lạt',
          estimated_cost: 180000,
          duration_minutes: 150,
          travel_time_minutes: 15,
          cultural_note: 'Quán cà phê vườn cúc họa mi nhìn thẳng xuống thung lũng nhà kính rực sáng đèn khi hoàng hôn buông xuống.',
          image_url: '../../images/destinations/place_camp.png',
          latitude: 11.9519,
          longitude: 108.4776
        }
      ]
    },
    MOCK_GENERATED_TRIP_DRAFT.days[2]
  ]
};

export const MOCK_APPLIED_TRIP_ACTIVE = {
  ...MOCK_REPLANNED_TRIP_DRAFT,
  status: 'ACTIVE',
  places_count: 6,
  applied_at: '2026-10-20T14:05:00+07:00'
};

export const MOCK_TRIPS_LIST = {
  total: 5,
  items: [
    {
      trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
      status: 'ACTIVE',
      title: 'Trốn phố về rừng Đà Lạt',
      destination: 'Đà Lạt, Lâm Đồng',
      cover_image_url: '../../images/destinations/dest_dalat.png',
      start_date: '2026-10-24',
      end_date: '2026-10-26',
      num_people: MOCK_APPLIED_TRIP_ACTIVE.num_people,
      match_score: MOCK_APPLIED_TRIP_ACTIVE.match_score,
      total_budget: MOCK_APPLIED_TRIP_ACTIVE.budget_summary.total_budget,
      total_estimated: MOCK_APPLIED_TRIP_ACTIVE.budget_summary.total_estimated,
      days_count: 3,
      places_count: 6,
      applied_at: MOCK_APPLIED_TRIP_ACTIVE.applied_at
    },
    {
      trip_id: 'trip_dalat_camp_20260218_02',
      status: 'COMPLETED',
      title: 'Cắm trại rừng thông',
      destination: 'Đà Lạt, Lâm Đồng',
      cover_image_url: '../../images/destinations/camping.png',
      start_date: '2026-02-18',
      end_date: '2026-02-21',
      num_people: 3,
      match_score: 94,
      total_budget: 7500000,
      total_estimated: 6900000,
      days_count: 4,
      places_count: 7,
      applied_at: '2026-02-10T09:00:00+07:00'
    },
    {
      trip_id: 'trip_dalat_winter_20251228_03',
      status: 'COMPLETED',
      title: 'Du lịch đông',
      destination: 'Đà Lạt, Lâm Đồng',
      cover_image_url: '../../images/destinations/nui_non_song_nuoc.png',
      start_date: '2025-12-28',
      end_date: '2025-12-31',
      num_people: 2,
      match_score: 92,
      total_budget: 5200000,
      total_estimated: 4850000,
      days_count: 4,
      places_count: 4,
      applied_at: '2025-12-20T10:15:00+07:00'
    },
    {
      trip_id: 'trip_dalat_3004_20250430_04',
      status: 'COMPLETED',
      title: 'Đi với cốt 30/4',
      destination: 'Đà Lạt, Lâm Đồng',
      cover_image_url: '../../images/destinations/dest_dalat.png',
      start_date: '2025-04-30',
      end_date: '2025-05-02',
      num_people: 4,
      match_score: 95,
      total_budget: 9600000,
      total_estimated: 9100000,
      days_count: 3,
      places_count: 8,
      applied_at: '2025-04-22T15:30:00+07:00'
    },
    {
      trip_id: 'trip_dalat_daquy_20241110_05',
      status: 'COMPLETED',
      title: 'Chuyến đi ngắm hoa dã quỳ',
      destination: 'Đà Lạt, Lâm Đồng',
      cover_image_url: '../../images/destinations/hoa_da_quy.jpg',
      start_date: '2024-11-10',
      end_date: '2024-11-12',
      num_people: 2,
      match_score: 93,
      total_budget: 4800000,
      total_estimated: 4500000,
      days_count: 3,
      places_count: 5,
      applied_at: '2024-11-01T08:00:00+07:00'
    }
  ]
};

export const MOCK_ERROR_RESPONSES = {
  BAD_REQUEST: {
    status: 400,
    error: {
      code: 'BAD_REQUEST',
      message: 'Ngân sách 500.000đ quá thấp cho chuyến đi 3 ngày 2 người tại Đà Lạt.',
      details: [
        { field: 'budget', reason: 'minimum_recommended_vnd: 2500000' }
      ]
    }
  },
  VALIDATION_ERROR: {
    status: 422,
    error: {
      code: 'VALIDATION_ERROR',
      message: 'Dữ liệu đầu vào chưa hợp lệ. Vui lòng kiểm tra lại ngày đi và ngân sách.',
      details: [
        { field: 'end_date', reason: 'end_date phải lớn hơn hoặc bằng start_date' },
        { field: 'budget', reason: 'budget phải là số dương' }
      ]
    }
  },
  UNAUTHORIZED: {
    status: 401,
    error: {
      code: 'UNAUTHORIZED',
      message: 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại để tiếp tục.',
      details: []
    }
  },
  RATE_LIMIT_EXCEEDED: {
    status: 429,
    error: {
      code: 'RATE_LIMIT_EXCEEDED',
      message: 'Bạn thao tác hơi nhanh. Vui lòng thử lại sau 45 giây.',
      retry_after: 45,
      details: []
    }
  },
  INTERNAL_SERVER_ERROR: {
    status: 500,
    error: {
      code: 'INTERNAL_SERVER_ERROR',
      message: 'Hệ thống lập kế hoạch AI đang tạm bận. Vui lòng thử lại sau ít phút.',
      details: []
    }
  },
  NETWORK_ERROR: {
    status: 0,
    error: {
      code: 'NETWORK_ERROR',
      message: 'Không thể kết nối tới máy chủ TripWise. Đang chuyển sang chế độ dữ liệu mẫu ngoại tuyến.',
      details: []
    }
  },
  TIMEOUT: {
    status: 408,
    error: {
      code: 'TIMEOUT',
      message: 'Yêu cầu quá thời gian chờ. Vui lòng kiểm tra kết nối và thử lại.',
      details: []
    }
  },
  FORBIDDEN: {
    status: 403,
    error: {
      code: 'FORBIDDEN',
      message: 'Bạn không thuộc nhóm chuyến đi này nên không thể thực hiện thao tác.',
      details: []
    }
  },
  NOT_FOUND: {
    status: 404,
    error: {
      code: 'NOT_FOUND',
      message: 'Mã mời hoặc tài nguyên yêu cầu không tồn tại.',
      details: []
    }
  },
  CONFLICT_CHECKIN: {
    status: 409,
    error: {
      code: 'ALREADY_CHECKED_IN',
      message: 'Bạn đã check-in tại địa điểm này trước đó rồi.',
      details: []
    }
  },
  OUT_OF_RANGE_CHECKIN: {
    status: 400,
    error: {
      code: 'CHECKIN_OUT_OF_RANGE',
      message: 'Bạn đang ở quá xa điểm đến (yêu cầu nằm trong bán kính 300m để check-in).',
      details: [{ field: 'distance_meters', max_allowed: 300 }]
    }
  }
};

// ==============================================================================
// WEEK 3 MOCK DATASETS (Group Invite/Join, GPS Check-in, Smart Notice, Explore)
// Mọi image_url đều khớp 100% file có thật trong frontend/src/images/
// ==============================================================================

export const MOCK_GROUP_INVITE = {
  trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
  invite_code: 'TW-DL88',
  invite_link: 'https://tripwise.app/join/TW-DL88',
  deep_link: 'tripwise://join/TW-DL88',
  expires_at: '2026-12-11T23:59:59+07:00',
  members: [
    {
      user_id: MOCK_USER.user_id,
      full_name: MOCK_USER.full_name,
      avatar_url: MOCK_USER.avatar_url,
      role: 'OWNER',
      joined_at: '2026-11-27T14:05:00+07:00'
    },
    {
      user_id: 'usr_minh_002',
      full_name: 'Minh Quân',
      avatar_url: '',
      role: 'MEMBER',
      joined_at: '2026-11-28T09:15:00+07:00'
    },
    {
      user_id: 'usr_thao_003',
      full_name: 'Thảo Vy',
      avatar_url: '',
      role: 'MEMBER',
      joined_at: '2026-11-29T18:30:00+07:00'
    }
  ]
};

export const MOCK_CHECKIN_RESPONSE = {
  trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
  item_id: 'item_d1_01',
  checked_in: true,
  checked_in_at: '2026-12-12T08:42:00+07:00',
  distance_meters: 31,
  checked_in_count: 2,
  total_members: 3,
  progress_label: '2/3 thành viên đã check-in',
  time_status: 'ON_TIME',
  schedule_adjusted: false,
  updated_items: []
};

export const MOCK_NOTIFICATIONS = {
  unread_count: 2,
  notifications: [
    {
      notification_id: 'ntf_weather_01',
      trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
      type: 'WEATHER_ALERT',
      title: 'Cảnh báo mưa rào lúc 15:00 tại khu vực ngoài trời',
      message: 'Dự báo mưa rào 75% vào buổi chiều Ngày 1 tại TP. Đà Lạt. TripWise đề xuất chuyển sang Bảo tàng Lâm Đồng (trong nhà, có mái che) cách đó 1,8 km.',
      is_read: false,
      created_at: '2026-12-12T10:15:00+07:00',
      action_required: true,
      conflict_payload: {
        item_id: 'item_d1_03_v2',
        reason: 'WEATHER_RAIN',
        suggested_place: {
          place_id: 'plc_bao_tang_lam_dong',
          place_name: 'Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu',
          category: 'culture',
          address: '4 Hùng Vương, Phường 10, TP. Đà Lạt',
          latitude: 11.9462,
          longitude: 108.4593,
          estimated_cost: 60000,
          opening_hours: '07:30 - 17:00',
          is_indoor: true,
          cultural_note: 'Lưu giữ hơn 15.000 hiện vật văn hóa các dân tộc Tây Nguyên và dinh thự thanh lịch của Nam Phương Hoàng Hậu.',
          image_url: '../../images/destinations/bao_tang_lam_dong.png'
        }
      }
    },
    {
      notification_id: 'ntf_traffic_02',
      trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
      type: 'TRAFFIC_ALERT',
      title: 'Ùn tắc cục bộ tuyến đèo Prenn hướng Thác Datanla',
      message: 'Lưu lượng xe tăng cao khung 08:30 – 10:00. Bạn có thể chuyển sang Ga Đà Lạt gần trung tâm để tiết kiệm 25 phút di chuyển.',
      is_read: false,
      created_at: '2026-12-13T07:45:00+07:00',
      action_required: true,
      conflict_payload: {
        item_id: 'item_d2_01_v2',
        reason: 'TRAFFIC_CONGESTION',
        suggested_place: {
          place_id: 'plc_ga_dalat',
          place_name: 'Ga Đà Lạt & Tuyến tàu cổ Trại Mát',
          category: 'culture',
          address: '1 Quang Trung, Phường 10, TP. Đà Lạt',
          latitude: 11.9415,
          longitude: 108.4547,
          estimated_cost: 100000,
          opening_hours: '07:30 - 17:30',
          is_indoor: true,
          cultural_note: 'Nhà ga xe lửa cổ nhất Đông Dương (1938) với 3 mái chóp mô phỏng đỉnh núi Langbiang và đầu máy hơi nước lịch sử.',
          image_url: '../../images/destinations/ga_dalat.png'
        }
      }
    },
    {
      notification_id: 'ntf_group_03',
      trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
      type: 'GROUP_ACTIVITY',
      title: 'Minh Quân vừa tham gia chuyến đi Đà Lạt 3N2Đ',
      message: 'Minh Quân đã tham gia nhóm qua mã mời TW-DL88. Hiện nhóm có 3 thành viên.',
      is_read: true,
      created_at: '2026-11-28T09:15:00+07:00',
      action_required: false,
      conflict_payload: null
    },
    {
      notification_id: 'ntf_remind_04',
      trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
      type: 'SCHEDULE_REMINDER',
      title: 'Nhắc lịch: Dinh III Bảo Đại bắt đầu lúc 08:30',
      message: 'Đừng quên mang áo khoác nhẹ và check-in GPS trong bán kính 300m khi tới cổng Dinh III.',
      is_read: true,
      created_at: '2026-12-12T07:50:00+07:00',
      action_required: false,
      conflict_payload: null
    }
  ]
};

export const MOCK_EXPLORE_PLACES = {
  destination: 'Đà Lạt, Lâm Đồng',
  total: 8,
  places: [
    {
      place_id: 'plc_dinh_3_bao_dai',
      place_name: 'Dinh III Bảo Đại',
      category: 'culture',
      address: '1 Triệu Việt Vương, Phường 4, TP. Đà Lạt',
      latitude: 11.9304,
      longitude: 108.4297,
      estimated_cost: 40000,
      opening_hours: '07:30 - 17:00',
      rating: 4.6,
      is_indoor: true,
      cultural_note: 'Biệt điện mùa hè của vị hoàng đế cuối cùng triều Nguyễn, mang đậm phong cách kiến trúc Art Deco Pháp thập niên 1930.',
      image_url: '../../images/destinations/dinh_iii_bao_dai.png'
    },
    {
      place_id: 'plc_ga_dalat',
      place_name: 'Ga Đà Lạt & Tuyến tàu cổ Trại Mát',
      category: 'culture',
      address: '1 Quang Trung, Phường 10, TP. Đà Lạt',
      latitude: 11.9415,
      longitude: 108.4547,
      estimated_cost: 50000,
      opening_hours: '07:30 - 17:30',
      rating: 4.7,
      is_indoor: true,
      cultural_note: 'Nhà ga xe lửa cổ nhất Đông Dương (1938) với 3 mái chóp mô phỏng đỉnh núi Langbiang và đầu máy hơi nước lịch sử.',
      image_url: '../../images/destinations/ga_dalat.png'
    },
    {
      place_id: 'plc_bao_tang_lam_dong',
      place_name: 'Bảo tàng Lâm Đồng & Cung Nam Phương Hoàng Hậu',
      category: 'culture',
      address: '4 Hùng Vương, Phường 10, TP. Đà Lạt',
      latitude: 11.9462,
      longitude: 108.4593,
      estimated_cost: 30000,
      opening_hours: '07:30 - 17:00',
      rating: 4.5,
      is_indoor: true,
      cultural_note: 'Lưu giữ hơn 15.000 hiện vật văn hóa các dân tộc Tây Nguyên và dinh thự thanh lịch của Nam Phương Hoàng Hậu.',
      image_url: '../../images/destinations/bao_tang_lam_dong.png'
    },
    {
      place_id: 'plc_tui_mo_to',
      place_name: 'Tiệm Cà Phê Túi Mơ To',
      category: 'shopping_cafe',
      address: 'Hẻm 31 Sào Nam, Phường 11, TP. Đà Lạt',
      latitude: 11.9519,
      longitude: 108.4776,
      estimated_cost: 90000,
      opening_hours: '07:45 - 21:30',
      rating: 4.7,
      is_indoor: false,
      cultural_note: 'Quán cà phê vườn cúc họa mi nhìn thẳng xuống thung lũng nhà kính rực sáng đèn khi hoàng hôn buông xuống.',
      image_url: '../../images/destinations/place_camp.png'
    },
    {
      place_id: 'plc_thac_datanla',
      place_name: 'Khu du lịch Thác Datanla',
      category: 'nature',
      address: 'QL20 Đèo Prenn, Phường 3, TP. Đà Lạt',
      latitude: 11.9032,
      longitude: 108.4496,
      estimated_cost: 130000,
      opening_hours: '07:00 - 17:00',
      rating: 4.5,
      is_indoor: false,
      cultural_note: 'Ngọn thác bắt nguồn từ thượng nguồn suối Tiên với truyền thuyết gắn liền với cộng đồng người K’Ho bản địa.',
      image_url: '../../images/destinations/thac_datanla.jpg'
    },
    {
      place_id: 'plc_doi_da_phu',
      place_name: 'Đồi thông Đa Phú (Săn mây sáng sớm)',
      category: 'nature',
      address: 'Phường 7, TP. Đà Lạt',
      latitude: 11.9951,
      longitude: 108.4142,
      estimated_cost: 60000,
      opening_hours: '05:00 - 18:00',
      rating: 4.8,
      is_indoor: false,
      cultural_note: 'Không gian đồi thông thoáng đãng nhìn toàn cảnh thung lũng sương sớm đặc trưng của cao nguyên Lâm Viên.',
      image_url: '../../images/destinations/doi_da_phu.jpg'
    },
    {
      place_id: 'plc_lau_ga_tao_ngo',
      place_name: 'Lẩu gà lá é Tao Ngộ',
      category: 'food',
      address: '5 Đường 3/4, Phường 3, TP. Đà Lạt',
      latitude: 11.9331,
      longitude: 108.4455,
      estimated_cost: 160000,
      opening_hours: '08:00 - 22:00',
      rating: 4.4,
      is_indoor: true,
      cultural_note: 'Món đặc sản kết hợp vị ngọt gà ta với hương thơm the nhẹ của lá é Phú Yên, rất hợp tiết trời se lạnh Đà Lạt.',
      image_url: '../../images/destinations/lau_ga_la_e.png'
    },
    {
      place_id: 'plc_ho_xuan_huong',
      place_name: 'Hồ Xuân Hương & Quảng trường Lâm Viên',
      category: 'nature',
      address: 'Đường Trần Quốc Toản, Phường 1, TP. Đà Lạt',
      latitude: 11.9404,
      longitude: 108.4446,
      estimated_cost: 0,
      opening_hours: '00:00 - 24:00',
      rating: 4.7,
      is_indoor: false,
      cultural_note: 'Trái tim xanh giữa lòng thành phố sương mù, hình thành từ năm 1919 và gắn liền với nhịp sống chậm của người Đà Lạt.',
      image_url: '../../images/destinations/ho_xuan_huong.png'
    }
  ]
};

// ==============================================================================
// WEEK 4 MOCK DATASETS (Group Expenses & Debt Simplification)
// Đồng bộ thành viên với MOCK_GROUP_INVITE (Linh Nguyễn, Minh Quân, Thảo Vy)
// ==============================================================================
export const MOCK_EXPENSES = [
  {
    expense_id: 'exp_dl_01',
    trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
    payer_id: MOCK_USER.user_id,
    title: 'Lẩu gà lá é Tao Ngộ (Bữa trưa cả nhóm)',
    amount: 450000,
    category: 'food',
    split_type: 'EQUAL',
    participant_ids: [MOCK_USER.user_id, 'usr_minh_002', 'usr_thao_003'],
    created_at: '2026-10-24T12:30:00+07:00',
    splits: [
      { user_id: MOCK_USER.user_id, owed_amount: 150000, is_settled: false },
      { user_id: 'usr_minh_002', owed_amount: 150000, is_settled: false },
      { user_id: 'usr_thao_003', owed_amount: 150000, is_settled: false }
    ]
  },
  {
    expense_id: 'exp_dl_02',
    trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
    payer_id: 'usr_minh_002',
    title: 'Thuê xe máy & xăng di chuyển 2 ngày',
    amount: 360000,
    category: 'transport',
    split_type: 'EQUAL',
    participant_ids: [MOCK_USER.user_id, 'usr_minh_002', 'usr_thao_003'],
    created_at: '2026-10-24T15:10:00+07:00',
    splits: [
      { user_id: MOCK_USER.user_id, owed_amount: 120000, is_settled: false },
      { user_id: 'usr_minh_002', owed_amount: 120000, is_settled: false },
      { user_id: 'usr_thao_003', owed_amount: 120000, is_settled: false }
    ]
  },
  {
    expense_id: 'exp_dl_03',
    trip_id: MOCK_APPLIED_TRIP_ACTIVE.trip_id,
    payer_id: MOCK_USER.user_id,
    title: 'Cà phê ngắm hoàng hôn Túi Mơ To',
    amount: 240000,
    category: 'shopping_cafe',
    split_type: 'EQUAL',
    participant_ids: [MOCK_USER.user_id, 'usr_minh_002', 'usr_thao_003'],
    created_at: '2026-10-24T17:20:00+07:00',
    splits: [
      { user_id: MOCK_USER.user_id, owed_amount: 80000, is_settled: false },
      { user_id: 'usr_minh_002', owed_amount: 80000, is_settled: false },
      { user_id: 'usr_thao_003', owed_amount: 80000, is_settled: false }
    ]
  }
];
