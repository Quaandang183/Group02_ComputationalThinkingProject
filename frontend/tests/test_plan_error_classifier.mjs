/**
 * Automated unit tests for Phase R1.2:
 * - frontend/src/js/features/trips/plan-error.js (all 12 error categories + structured reason_code priority)
 * - Exact ChatGPT independent review repro: "Địa điểm vượt quá giờ kết thúc hoạt động trong ngày (07:30)."
 * - Never classifies standalone "vượt" as budget; never leaks raw internal codes.
 */
import assert from 'node:assert/strict';
import {
  formatFriendlyPlanError,
  PLAN_ERROR_MESSAGES
} from '../src/js/features/trips/plan-error.js';

const INTERNAL_LEAK_RE =
  /\b(?:HTTP_\d{3}|GEMINI_[A-Z0-9_]+|PROVIDER_[A-Z0-9_]+|FEASIBILITY_CONFLICT|DISALLOWED_OR_EXCLUDED_PLACE|OUTSIDE_ACTIVITY_WINDOW|BUDGET_EXCEEDED_LOGISTICS|REQUIRED_PLACES_OVER_BUDGET|DAILY_CUTOFF_EXCEEDED|ACCOMMODATION_CAPACITY_INSUFFICIENT|INSUFFICIENT_ACCOMMODATION_CAPACITY)\b|traceback|sqlalchemy|psycopg/i;

const cases = [
  {
    name: 'Exact backend return leg time conflict',
    error: { status: 422, message: 'Địa điểm vượt quá giờ bắt đầu chặng trở về.' },
    expected: PLAN_ERROR_MESSAGES.RETURN_TRANSPORT,
    forbid: /ngân sách/i
  },
  // Exact ChatGPT independent review reproduction!
  {
    name: 'Exact repro: exceeds daily cutoff must NOT mention budget',
    error: { status: 422, code: 'HTTP_422', message: 'Địa điểm vượt quá giờ kết thúc hoạt động trong ngày (07:30).' },
    expected: PLAN_ERROR_MESSAGES.DAILY_CUTOFF,
    forbid: /ngân sách|thiếu tiền|lưu trú tiết kiệm/i
  },
  // 1. Daily cutoff via structured reason_code (beats conflicting text)
  {
    name: 'Structured reason_code DAILY_CUTOFF_EXCEEDED wins over generic text',
    error: { status: 422, code: 'HTTP_422', reason_code: 'DAILY_CUTOFF_EXCEEDED', message: 'Không thể tạo lịch trình hợp lệ.' },
    expected: PLAN_ERROR_MESSAGES.DAILY_CUTOFF
  },
  // 2. Return transport conflict
  {
    name: 'Exceeds return departure time',
    error: { status: 422, message: 'Hoạt động vượt quá giờ khởi hành chuyến về lúc 14:00.' },
    expected: PLAN_ERROR_MESSAGES.RETURN_TRANSPORT,
    forbid: /ngân sách/i
  },
  {
    name: 'Structured RETURN_TRANSPORT_CONFLICT',
    error: { status: 422, reason_code: 'RETURN_TRANSPORT_CONFLICT', message: 'Chi tiết kỹ thuật' },
    expected: PLAN_ERROR_MESSAGES.RETURN_TRANSPORT
  },
  // 3. Check-in / check-out conflict
  {
    name: 'Check-in/check-out conflict',
    error: { status: 422, message: 'Giờ đến vượt quá giờ nhận phòng tiêu chuẩn.' },
    expected: PLAN_ERROR_MESSAGES.CHECKIN_CHECKOUT,
    forbid: /ngân sách/i
  },
  {
    name: 'Structured CHECKIN_CHECKOUT_CONFLICT',
    error: { status: 422, reason_code: 'CHECKIN_CHECKOUT_CONFLICT', message: 'Conflict' },
    expected: PLAN_ERROR_MESSAGES.CHECKIN_CHECKOUT
  },
  // 4. Place closed / opening hours
  {
    name: 'Place closed in selected window',
    error: { status: 422, message: 'Địa điểm đã đóng cửa trong khung giờ 18:00-21:00.' },
    expected: PLAN_ERROR_MESSAGES.PLACE_CLOSED,
    forbid: /ngân sách/i
  },
  {
    name: 'Structured OUTSIDE_OPENING_HOURS',
    error: { status: 422, reason_code: 'OUTSIDE_OPENING_HOURS', message: 'Closed' },
    expected: PLAN_ERROR_MESSAGES.PLACE_CLOSED
  },
  // 5. Budget genuinely insufficient
  {
    name: 'Structured BUDGET_EXCEEDED_LOGISTICS',
    error: {
      status: 422,
      code: 'HTTP_422',
      reason_code: 'BUDGET_EXCEEDED_LOGISTICS',
      message: 'Chi phí dự kiến ước tính từ 300.000đ đến 650.000đ, vượt ngân sách 80.000đ ít nhất 220.000đ.'
    },
    expected: PLAN_ERROR_MESSAGES.BUDGET
  },
  {
    name: 'Structured REQUIRED_PLACES_OVER_BUDGET',
    error: { status: 422, reason_code: 'REQUIRED_PLACES_OVER_BUDGET', message: 'Over' },
    expected: PLAN_ERROR_MESSAGES.BUDGET
  },
  {
    name: 'Text-only budget error (explicit budget phrase)',
    error: { status: 422, message: 'Tổng chi phí vượt quá ngân sách đã đặt.' },
    expected: PLAN_ERROR_MESSAGES.BUDGET
  },
  {
    name: 'Conflict 409 BUDGET_EXCEEDED',
    error: { status: 409, code: 'BUDGET_EXCEEDED', message: 'Budget exceeded' },
    expected: PLAN_ERROR_MESSAGES.BUDGET
  },
  // 6. Insufficient catalog places
  {
    name: 'Structured EMPTY_CATALOG',
    error: { status: 422, reason_code: 'EMPTY_CATALOG', message: 'Không có địa điểm.' },
    expected: PLAN_ERROR_MESSAGES.INSUFFICIENT_PLACES
  },
  {
    name: 'Text-only insufficient places',
    error: { status: 422, message: 'Điểm đến này chưa đủ điểm phù hợp.' },
    expected: PLAN_ERROR_MESSAGES.INSUFFICIENT_PLACES
  },
  // 7. Insufficient sightseeing time
  {
    name: 'Text-only insufficient sightseeing time',
    error: { status: 422, message: 'Khoảng thời gian tham quan quá ngắn cho lịch trình.' },
    expected: PLAN_ERROR_MESSAGES.INSUFFICIENT_TIME
  },
  {
    name: 'Structured TRIP_TOO_SHORT',
    error: { status: 422, reason_code: 'TRIP_TOO_SHORT', message: 'Too short' },
    expected: PLAN_ERROR_MESSAGES.INSUFFICIENT_TIME
  },
  // 8. Server connection / network error
  {
    name: 'Network error',
    error: { status: 0, code: 'NETWORK_ERROR', message: 'Failed to fetch' },
    expected: PLAN_ERROR_MESSAGES.NETWORK
  },
  // 9. AI provider temporary failure
  {
    name: 'AI provider 503',
    error: { status: 503, code: 'SERVICE_UNAVAILABLE', message: 'GEMINI_HTTP_503 provider down' },
    expected: PLAN_ERROR_MESSAGES.AI_UNAVAILABLE
  },
  {
    name: 'Timeout 408',
    error: { status: 408, code: 'TIMEOUT', message: 'Yêu cầu quá thời gian chờ.' },
    expected: PLAN_ERROR_MESSAGES.TIMEOUT
  },
  // 10. Multi-constraint combined error -> NEUTRAL message (must NOT blame budget!)
  {
    name: 'Combined time + budget + opening hours returns neutral message',
    error: {
      status: 422,
      message: 'Không thể tạo lịch trình hợp lệ phù hợp đồng thời với ngày đi, khung giờ di chuyển, giờ mở cửa và ngân sách hiện tại.'
    },
    expected: PLAN_ERROR_MESSAGES.MULTI_CONSTRAINT,
    forbid: /thiếu tiền|lưu trú tiết kiệm|tăng ngân sách/i
  },
  {
    name: 'Structured INFEASIBLE_MULTI_CONSTRAINT with raw code stripped',
    error: { status: 422, reason_code: 'INFEASIBLE_MULTI_CONSTRAINT', message: 'FEASIBILITY_CONFLICT HTTP_422' },
    expected: PLAN_ERROR_MESSAGES.MULTI_CONSTRAINT
  },
  // 11. Auth error
  {
    name: 'Auth 401',
    error: { status: 401, code: 'UNAUTHORIZED', message: 'Token expired' },
    expected: PLAN_ERROR_MESSAGES.AUTH
  },
  {
    name: 'Forbidden 403',
    error: { status: 403, code: 'FORBIDDEN', message: 'Forbidden' },
    expected: PLAN_ERROR_MESSAGES.FORBIDDEN
  },
  // 12. Invalid input
  {
    name: 'Field validation error 422',
    error: {
      status: 422,
      code: 'VALIDATION_ERROR',
      message: "Dữ liệu đầu vào không hợp lệ tại trường 'end_date'.",
      details: [{ field: 'end_date', message: 'Invalid date' }]
    },
    expected: PLAN_ERROR_MESSAGES.INVALID_INPUT
  },
  // 13. Standalone "vượt" with unrelated word MUST NOT blame budget
  {
    name: 'Standalone vượt word without budget context returns neutral message',
    error: { status: 422, message: 'Số lượng điểm dừng vượt giới hạn cho phép.' },
    expected: PLAN_ERROR_MESSAGES.MULTI_CONSTRAINT,
    forbid: /chưa đủ|thiếu tiền|lưu trú tiết kiệm|tăng ngân sách/i
  },
  // 14. Structured reason_code inside details[] array (FastAPI envelope shape)
  {
    name: 'reason_code extracted from error.details array',
    error: {
      status: 422,
      code: 'HTTP_422',
      message: 'Địa điểm vượt quá giới hạn.',
      details: [{ field: 'reason_code', actual: 'DAILY_CUTOFF_EXCEEDED' }]
    },
    expected: PLAN_ERROR_MESSAGES.DAILY_CUTOFF,
    forbid: /ngân sách/i
  },
  // 15. Internal traceback/SQL never leaks
  {
    name: 'Raw traceback masked cleanly',
    error: { status: 500, code: 'INTERNAL_SERVER_ERROR', message: 'Traceback SQLAlchemy OperationalError HTTP_500' },
    expected: PLAN_ERROR_MESSAGES.AI_UNAVAILABLE
  },
  // 16. Accommodation capacity shortfall (must suggest rooms / changing stay, NEVER blame budget!)
  {
    name: 'Structured ACCOMMODATION_CAPACITY_INSUFFICIENT with recommended_rooms=2',
    error: {
      status: 422,
      code: 'INSUFFICIENT_ACCOMMODATION_CAPACITY',
      details: [
        { field: 'reason_code', actual: 'ACCOMMODATION_CAPACITY_INSUFFICIENT' },
        { field: 'recommended_rooms', actual: 2 }
      ],
      message: 'Các nơi lưu trú phù hợp hiện có sức chứa tối đa 2 khách mỗi phòng/căn nên 1 phòng chưa đủ chỗ cho 3 khách. Bạn vui lòng chọn 2 phòng hoặc đổi nơi lưu trú khác.'
    },
    expected: 'Số phòng đã chọn chưa đủ chỗ cho số khách của chuyến đi. Bạn hãy chọn 2 phòng hoặc đổi nơi lưu trú khác.',
    forbid: /ngân sách|thiếu tiền|lưu trú tiết kiệm/i
  },
  {
    name: 'Generic accommodation capacity shortfall without room number',
    error: {
      status: 422,
      reason_code: 'ACCOMMODATION_CAPACITY_INSUFFICIENT',
      message: "Lưu trú 'Củi Homestay' (1 phòng/căn × 2 khách = tối đa 2 khách) không đủ sức chứa cho 3 khách."
    },
    expected: PLAN_ERROR_MESSAGES.ACCOMMODATION_CAPACITY,
    forbid: /ngân sách|thiếu tiền/i
  }
];

let passed = 0;
for (const tc of cases) {
  const actual = formatFriendlyPlanError(tc.error);
  assert.equal(actual, tc.expected, `[${tc.name}] expected "${tc.expected}", got "${actual}"`);
  assert.doesNotMatch(actual, INTERNAL_LEAK_RE, `[${tc.name}] leaked internal code in "${actual}"`);
  if (tc.forbid) {
    assert.doesNotMatch(actual, tc.forbid, `[${tc.name}] matched forbidden pattern in "${actual}"`);
  }
  passed += 1;
}

console.log(`ALL ${passed}/${cases.length} plan-error classifier tests PASSED.`);
