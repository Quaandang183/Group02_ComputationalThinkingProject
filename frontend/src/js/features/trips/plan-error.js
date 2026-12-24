/**
 * // Đường dẫn: frontend/src/js/features/trips/plan-error.js
 * Pure error classifier & friendly Vietnamese message formatter for plan.html.
 *
 * Priority order:
 * 1. Transport / Auth / Rate-limit / AI provider status & structured codes.
 * 2. Backend structured `reason_code` / `code` (exact deterministic mapping).
 * 3. Conservative text analysis (NEVER matches standalone "vượt" as budget;
 *    returns a neutral message whenever multiple constraint groups apply).
 */

const MESSAGES = Object.freeze({
  DAILY_CUTOFF:
    'Thời gian tham quan chưa phù hợp với giờ kết thúc ngày. Bạn hãy điều chỉnh ghi chú giờ kết thúc hoặc ngày đi.',
  RETURN_TRANSPORT:
    'Thời gian tham quan chưa kịp giờ khởi hành chuyến về. Bạn hãy điều chỉnh giờ về hoặc giảm bớt điểm dừng.',
  CHECKIN_CHECKOUT:
    'Khung giờ nhận hoặc trả phòng chưa phù hợp với lịch di chuyển. Bạn hãy điều chỉnh giờ khởi hành hoặc ngày đi.',
  ACCOMMODATION_CAPACITY:
    'Số phòng hoặc nơi lưu trú đã chọn chưa đủ chỗ cho số khách của chuyến đi. Bạn hãy tăng số phòng hoặc đổi nơi lưu trú khác.',
  PLACE_CLOSED:
    'Địa điểm hiện đóng cửa trong khung giờ đã chọn. Bạn hãy điều chỉnh thời gian tham quan hoặc đổi địa điểm khác.',
  BUDGET:
    'Ngân sách chưa đủ cho chuyến đi này. Bạn có thể tăng ngân sách hoặc chọn nơi lưu trú tiết kiệm hơn.',
  INSUFFICIENT_PLACES:
    'Điểm đến này chưa có đủ địa điểm phù hợp cho số ngày đã chọn. Bạn hãy chọn điểm đến khác hoặc rút ngắn chuyến đi.',
  INSUFFICIENT_TIME:
    'Thời gian tham quan chưa phù hợp. Bạn hãy điều chỉnh giờ khởi hành hoặc giờ kết thúc ngày.',
  NETWORK:
    'Không thể kết nối tới máy chủ TripWise. Vui lòng kiểm tra kết nối mạng hoặc địa chỉ máy chủ.',
  TIMEOUT:
    'Yêu cầu quá thời gian chờ. Vui lòng kiểm tra kết nối và thử lại.',
  AI_UNAVAILABLE:
    'Dịch vụ AI tạm thời gián đoạn. Vui lòng thử lại sau ít phút.',
  RATE_LIMIT:
    'Bạn thao tác hơi nhanh. Vui lòng đợi vài giây rồi thử lại.',
  AUTH:
    'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại để tiếp tục.',
  FORBIDDEN:
    'Bạn không có quyền thực hiện thao tác này.',
  INVALID_INPUT:
    'Thông tin chuyến đi chưa hợp lệ. Bạn hãy kiểm tra lại ngày đi, số khách và ngân sách.',
  MULTI_CONSTRAINT:
    'Chưa tìm được lịch trình phù hợp. Bạn hãy điều chỉnh thời gian, ngân sách hoặc sở thích.'
});

const INTERNAL_CODE_RE =
  /\b(?:HTTP_\d{3}|GEMINI_[A-Z0-9_]+|PROVIDER_[A-Z0-9_]+|FEASIBILITY_CONFLICT|VALIDATION_ERROR|DISALLOWED_OR_EXCLUDED_PLACE|OUTSIDE_ACTIVITY_WINDOW|OUTSIDE_OPENING_HOURS|BUDGET_EXCEEDED[A-Z0-9_]*|REQUIRED_PLACES_OVER_BUDGET|DAILY_CUTOFF_EXCEEDED|ACCOMMODATION_CAPACITY_INSUFFICIENT|INSUFFICIENT_ACCOMMODATION_CAPACITY|INFEASIBLE_MULTI_CONSTRAINT|EMPTY_CATALOG|REQUIRED_PLACE_INVALID|SERVICE_UNAVAILABLE|INTERNAL_SERVER_ERROR)\b[:\-\s]*/gi;

const REASON_CODE_MAP = Object.freeze({
  // Daily cutoff
  DAILY_CUTOFF_EXCEEDED: MESSAGES.DAILY_CUTOFF,
  CUTOFF_BLOCKS_ALL_PLACES: MESSAGES.DAILY_CUTOFF,
  // Return transport
  RETURN_TRANSPORT_CONFLICT: MESSAGES.RETURN_TRANSPORT,
  EXCEEDS_RETURN_DEPARTURE: MESSAGES.RETURN_TRANSPORT,
  // Check-in / check-out & accommodation capacity
  CHECKIN_CHECKOUT_CONFLICT: MESSAGES.CHECKIN_CHECKOUT,
  STAY_WINDOW_CONFLICT: MESSAGES.CHECKIN_CHECKOUT,
  LOGISTICS_TIME_CONFLICT: MESSAGES.CHECKIN_CHECKOUT,
  CONFIRMED_BOOKING_TIME_CONFLICT: MESSAGES.CHECKIN_CHECKOUT,
  ACCOMMODATION_CAPACITY_INSUFFICIENT: MESSAGES.ACCOMMODATION_CAPACITY,
  INSUFFICIENT_ACCOMMODATION_CAPACITY: MESSAGES.ACCOMMODATION_CAPACITY,
  // Opening hours / closed
  OUTSIDE_OPENING_HOURS: MESSAGES.PLACE_CLOSED,
  PLACE_CLOSED: MESSAGES.PLACE_CLOSED,
  OPENING_HOURS_CONFLICT: MESSAGES.PLACE_CLOSED,
  // Budget genuinely insufficient
  BUDGET_EXCEEDED: MESSAGES.BUDGET,
  BUDGET_EXCEEDED_LOGISTICS: MESSAGES.BUDGET,
  BUDGET_INSUFFICIENT: MESSAGES.BUDGET,
  REQUIRED_PLACES_OVER_BUDGET: MESSAGES.BUDGET,
  // Catalog / destination
  EMPTY_CATALOG: MESSAGES.INSUFFICIENT_PLACES,
  INSUFFICIENT_PLACES: MESSAGES.INSUFFICIENT_PLACES,
  UNSUPPORTED_DESTINATION: MESSAGES.INSUFFICIENT_PLACES,
  REQUIRED_PLACE_INVALID: MESSAGES.INSUFFICIENT_PLACES,
  // Insufficient sightseeing time / schedule window
  INSUFFICIENT_TIME: MESSAGES.INSUFFICIENT_TIME,
  TRIP_TOO_SHORT: MESSAGES.INSUFFICIENT_TIME,
  OUTSIDE_ACTIVITY_WINDOW: MESSAGES.INSUFFICIENT_TIME,
  SCHEDULE_WINDOW_CONFLICT: MESSAGES.INSUFFICIENT_TIME,
  // Multi-constraint neutral fallback
  INFEASIBLE_MULTI_CONSTRAINT: MESSAGES.MULTI_CONSTRAINT,
  FEASIBILITY_CONFLICT: MESSAGES.MULTI_CONSTRAINT,
  PLAN_INFEASIBLE: MESSAGES.MULTI_CONSTRAINT,
  // Auth / permissions / network / provider
  UNAUTHORIZED: MESSAGES.AUTH,
  FORBIDDEN: MESSAGES.FORBIDDEN,
  NETWORK_ERROR: MESSAGES.NETWORK,
  TIMEOUT: MESSAGES.TIMEOUT,
  RATE_LIMIT_EXCEEDED: MESSAGES.RATE_LIMIT,
  SERVICE_UNAVAILABLE: MESSAGES.AI_UNAVAILABLE
});

export function extractStructuredReasonCode(error) {
  if (!error || typeof error !== 'object') return '';
  if (typeof error.reason_code === 'string' && error.reason_code.trim()) {
    return error.reason_code.trim().toUpperCase();
  }
  if (Array.isArray(error.details)) {
    const found = error.details.find(
      (d) => d?.field === 'reason_code' && typeof d?.actual === 'string' && d.actual.trim()
    );
    if (found) return found.actual.trim().toUpperCase();
  }
  if (typeof error.conflictData?.reason_code === 'string' && error.conflictData.reason_code.trim()) {
    return error.conflictData.reason_code.trim().toUpperCase();
  }
  if (typeof error.code === 'string' && error.code.trim()) {
    return error.code.trim().toUpperCase();
  }
  return '';
}

function collectCleanedText(error) {
  const parts = [];
  if (typeof error?.message === 'string' && error.message.trim()) {
    parts.push(error.message.trim());
  }
  if (Array.isArray(error?.issues)) {
    for (const issue of error.issues) {
      if (typeof issue === 'string' && issue.trim()) parts.push(issue.trim());
    }
  }
  if (Array.isArray(error?.details)) {
    for (const d of error.details) {
      if (d?.field === 'issues' && Array.isArray(d?.actual)) {
        for (const issue of d.actual) {
          if (typeof issue === 'string' && issue.trim()) parts.push(issue.trim());
        }
      }
    }
  }
  return parts
    .join(' ')
    .replace(INTERNAL_CODE_RE, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function extractRecommendedRooms(error) {
  if (!error || typeof error !== 'object') return null;
  if (Number.isInteger(error.recommended_rooms) && error.recommended_rooms >= 2) {
    return error.recommended_rooms;
  }
  if (Array.isArray(error.details)) {
    const found = error.details.find(
      (d) => d?.field === 'recommended_rooms' && Number.isInteger(Number(d?.actual)) && Number(d.actual) >= 2
    );
    if (found) return Number(found.actual);
  }
  const msg = typeof error.message === 'string' ? error.message : '';
  const m = msg.match(/chọn\s+(?:từ\s+)?(\d+)\s+phòng/i);
  if (m) {
    const parsed = parseInt(m[1], 10);
    if (Number.isInteger(parsed) && parsed >= 2 && parsed <= 50) return parsed;
  }
  return null;
}

function formatAccommodationCapacityMessage(error) {
  const recRooms = extractRecommendedRooms(error);
  if (recRooms) {
    return `Số phòng đã chọn chưa đủ chỗ cho số khách của chuyến đi. Bạn hãy chọn ${recRooms} phòng hoặc đổi nơi lưu trú khác.`;
  }
  return MESSAGES.ACCOMMODATION_CAPACITY;
}

function hasFieldValidationDetails(error) {
  if (!Array.isArray(error?.details) || error.details.length === 0) return false;
  return error.details.some(
    (d) =>
      typeof d?.field === 'string' &&
      d.field.length > 0 &&
      !['reason_code', 'issues', 'message', 'code'].includes(d.field)
  );
}

export function formatFriendlyPlanError(error) {
  const status = Number(error?.status || 0);
  const code = typeof error?.code === 'string' ? error.code.trim().toUpperCase() : '';
  const reasonCode = extractStructuredReasonCode(error);

  // 1. Deterministic transport / auth / rate-limit / provider checks
  if (status === 401 || code === 'UNAUTHORIZED' || reasonCode === 'UNAUTHORIZED') {
    return MESSAGES.AUTH;
  }
  if (status === 403 || code === 'FORBIDDEN' || reasonCode === 'FORBIDDEN') {
    return MESSAGES.FORBIDDEN;
  }
  if (status === 0 && (!code || code === 'NETWORK_ERROR')) {
    return MESSAGES.NETWORK;
  }
  if (code === 'NETWORK_ERROR') {
    return MESSAGES.NETWORK;
  }
  if (status === 408 || code === 'TIMEOUT') {
    return MESSAGES.TIMEOUT;
  }
  if (status === 429 || code === 'RATE_LIMIT_EXCEEDED') {
    return MESSAGES.RATE_LIMIT;
  }
  if (
    status === 503 ||
    code === 'SERVICE_UNAVAILABLE' ||
    reasonCode === 'SERVICE_UNAVAILABLE' ||
    reasonCode.startsWith('GEMINI_') ||
    reasonCode.startsWith('PROVIDER_')
  ) {
    return MESSAGES.AI_UNAVAILABLE;
  }

  // 2. Deterministic backend reason_code / error code mapping
  if (
    reasonCode === 'ACCOMMODATION_CAPACITY_INSUFFICIENT' ||
    reasonCode === 'INSUFFICIENT_ACCOMMODATION_CAPACITY' ||
    code === 'ACCOMMODATION_CAPACITY_INSUFFICIENT' ||
    code === 'INSUFFICIENT_ACCOMMODATION_CAPACITY'
  ) {
    return formatAccommodationCapacityMessage(error);
  }
  if (reasonCode && Object.prototype.hasOwnProperty.call(REASON_CODE_MAP, reasonCode)) {
    return REASON_CODE_MAP[reasonCode];
  }
  if (code && Object.prototype.hasOwnProperty.call(REASON_CODE_MAP, code)) {
    return REASON_CODE_MAP[code];
  }

  // 3. Conservative text analysis (only when backend did not send a specific reason_code)
  const cleaned = collectCleanedText(error);
  const low = cleaned.toLowerCase();

  // Check explicit server/network/provider failure text
  if (/failed to fetch|networkerror|không thể kết nối tới máy chủ/i.test(low)) {
    return MESSAGES.NETWORK;
  }
  if (/quá thời gian chờ|timeout/i.test(low)) {
    return MESSAGES.TIMEOUT;
  }
  if (/gemini|nhà cung cấp ai|dịch vụ ai.*không khả dụng|tạm quá tải/i.test(low)) {
    return MESSAGES.AI_UNAVAILABLE;
  }

  // Explicit request-field validation errors (e.g. invalid start_date/end_date/budget format)
  if (
    (code === 'VALIDATION_ERROR' && hasFieldValidationDetails(error)) ||
    /dữ liệu đầu vào không hợp lệ|không hợp lệ tại trường|ngày bắt đầu.*phải|số ngày.*không hợp lệ|phải từ 1 đến 30 ngày/i.test(low)
  ) {
    return MESSAGES.INVALID_INPUT;
  }

  // Detect distinct constraint groups independently.
  // CRITICAL: NEVER match standalone "vượt" as a budget error!
  const hasDailyCutoff =
    /giờ kết thúc(?:\s+hoạt động|\s+ngày|\s+tham quan)?|kết thúc ngày|kết thúc hoạt động trong ngày/.test(low);
  const hasReturnTransport =
    /chặng trở về|chuyến về|giờ về|giờ khởi hành\s+(?:chiều\s+)?về|kịp\s+(?:giờ\s+)?(?:chuyến\s+)?về/.test(low);
  const hasCheckInOut =
    /nhận phòng|trả phòng|check[\s\-]?in|check[\s\-]?out/.test(low);
  const hasClosed =
    /đóng cửa|ngoài giờ mở cửa|không mở cửa|chưa mở cửa/.test(low);
  const hasGeneralTime =
    /khung giờ|quá ngắn|chưa đủ thời gian|không đủ thời gian|giờ di chuyển|giờ khởi hành|giờ hoạt động|chỉ có lịch di chuyển/.test(low);
  const hasTime = hasDailyCutoff || hasReturnTransport || hasCheckInOut || hasClosed || hasGeneralTime;

  const hasBudget =
    /ngân sách|chi phí|không đủ tiền|vượt\s+(?:quá\s+)?(?:tổng\s+)?(?:ngân sách|mức chi|hạn mức)|shortfall|\bbudget\b/.test(low);

  const hasCatalog =
    /chưa đủ điểm|chưa có địa điểm|không có địa điểm|không có điểm phù hợp|chưa có dữ liệu.*điểm đến|điểm đến.*chưa.*hỗ trợ|chưa hỗ trợ/.test(low);

  const hasCapacity =
    /sức chứa|không đủ chỗ|chưa đủ chỗ|thiếu chỗ|khách\s*mỗi\s*phòng|khách\/phòng|bổ sung phòng|tăng số phòng/.test(low);

  const groupCount = Number(hasTime) + Number(hasBudget) + Number(hasCatalog) + Number(hasCapacity);

  // Multiple constraints combined -> ALWAYS return neutral multi-constraint guidance
  if (groupCount >= 2 || /đồng thời/.test(low)) {
    return MESSAGES.MULTI_CONSTRAINT;
  }

  if (hasCapacity) {
    return formatAccommodationCapacityMessage(error);
  }

  if (hasTime) {
    if (hasReturnTransport) return MESSAGES.RETURN_TRANSPORT;
    if (hasCheckInOut) return MESSAGES.CHECKIN_CHECKOUT;
    if (hasClosed) return MESSAGES.PLACE_CLOSED;
    if (hasDailyCutoff) return MESSAGES.DAILY_CUTOFF;
    return MESSAGES.INSUFFICIENT_TIME;
  }

  if (hasBudget) {
    return MESSAGES.BUDGET;
  }

  if (hasCatalog) {
    return MESSAGES.INSUFFICIENT_PLACES;
  }

  if (status >= 500 || /traceback|sqlalchemy|psycopg|internal/i.test(low)) {
    return MESSAGES.AI_UNAVAILABLE;
  }

  return MESSAGES.MULTI_CONSTRAINT;
}

export { MESSAGES as PLAN_ERROR_MESSAGES };
