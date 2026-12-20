/**
 * // Đường dẫn: frontend/src/js/core/api-client.js
 * TripWise - Shared HTTP Client (Fetch + AbortController Timeout + In-Flight Deduplication + Error Translation)
 */

import {
  DEFAULT_TIMEOUT_MS,
  AI_TIMEOUT_MS,
  isAiEndpoint,
  buildEndpointUrl
} from './config.js';
import { getToken, clearAuthSession } from './auth-storage.js';

const inFlightRequests = new Map();

export class ApiError extends Error {
  constructor({
    status = 0,
    code = 'UNKNOWN_ERROR',
    reasonCode = null,
    message = 'Đã xảy ra lỗi không xác định.',
    details = [],
    issues = null,
    retryAfter = null,
    conflictData = null
  } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.reason_code = reasonCode || null;
    this.details = details;
    this.issues = Array.isArray(issues) ? issues : null;
    this.retryAfter = retryAfter;
    this.conflictData = conflictData;
  }
}

function extractReasonCode(payload, details = []) {
  const detailObj =
    payload?.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
      ? payload.detail
      : null;
  if (typeof detailObj?.reason_code === 'string' && detailObj.reason_code.trim()) {
    return detailObj.reason_code.trim();
  }
  if (typeof payload?.error?.reason_code === 'string' && payload.error.reason_code.trim()) {
    return payload.error.reason_code.trim();
  }
  if (Array.isArray(details)) {
    const found = details.find((d) => d?.field === 'reason_code' && typeof d?.actual === 'string' && d.actual.trim());
    if (found) return found.actual.trim();
  }
  return null;
}

function extractIssuesList(payload, details = []) {
  const detailObj =
    payload?.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
      ? payload.detail
      : null;
  if (Array.isArray(detailObj?.issues)) {
    return detailObj.issues.map((x) => String(x || '').trim()).filter(Boolean);
  }
  if (Array.isArray(details)) {
    const found = details.find((d) => d?.field === 'issues' && Array.isArray(d?.actual));
    if (found) return found.actual.map((x) => String(x || '').trim()).filter(Boolean);
  }
  return null;
}

function getLoginRedirectPath() {
  if (typeof window === 'undefined') return '../auth/login.html';
  const pathname = window.location.pathname.replace(/\\/g, '/').toLowerCase();
  if (pathname.includes('/screens/auth/')) {
    return './login.html';
  }
  if (pathname.includes('/screens/')) {
    return '../auth/login.html';
  }
  return './src/screens/auth/login.html';
}

function isOnLoginPage() {
  if (typeof window === 'undefined') return false;
  return window.location.pathname.replace(/\\/g, '/').toLowerCase().endsWith('/login.html');
}

function extractValidationMessage(payload) {
  if (!payload || typeof payload !== 'object') {
    return 'Dữ liệu nhập chưa hợp lệ. Vui lòng kiểm tra lại thông tin.';
  }
  if (payload.error && payload.error.message) {
    return payload.error.message;
  }
  if (Array.isArray(payload.detail) && payload.detail.length > 0) {
    const first = payload.detail[0];
    if (typeof first === 'string') return first;
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : '';
    const msg = first.msg || 'Giá trị không hợp lệ';
    return field ? `Trường "${field}": ${msg}` : msg;
  }
  if (payload.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)) {
    if (typeof payload.detail.message === 'string' && payload.detail.message.trim()) {
      return payload.detail.message.trim();
    }
  }
  if (typeof payload.detail === 'string') {
    return payload.detail;
  }
  if (typeof payload.message === 'string') {
    return payload.message;
  }
  return 'Dữ liệu đầu vào chưa hợp lệ. Vui lòng kiểm tra lại.';
}

function extractDetailMessage(payload) {
  if (!payload || typeof payload !== 'object') return '';
  if (typeof payload.error?.message === 'string' && payload.error.message.trim()) {
    return payload.error.message.trim();
  }
  if (payload.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)) {
    if (typeof payload.detail.message === 'string' && payload.detail.message.trim()) {
      return payload.detail.message.trim();
    }
  }
  if (typeof payload.detail === 'string' && payload.detail.trim()) {
    return payload.detail.trim();
  }
  if (typeof payload.message === 'string' && payload.message.trim()) {
    return payload.message.trim();
  }
  return '';
}

function sanitizeServerErrorMessage(rawMessage, fallback) {
  const msg = String(rawMessage || '').trim();
  if (!msg) return fallback;
  // Never leak raw tracebacks, SQL errors, internal validation codes, raw provider strings, or secret-like strings to end users.
  if (
    /traceback|sqlalchemy|psycopg|operationalerror|integrityerror|file\s+"[^"]+"|aiza[0-9a-z_-]{10,}|bearer\s+[a-z0-9._-]+|GEMINI_[A-Z0-9_]+|DISALLOWED_OR_EXCLUDED_PLACE|INVALID_ACTIVITY_WINDOW|OPENING_HOURS_CONFLICT|DUPLICATE_PLACE|WRONG_DAY_COUNT|google\.genai|generativelanguage\.googleapis/i.test(
      msg
    )
  ) {
    return fallback;
  }
  return msg.slice(0, 320);
}

function parseRetryAfterSeconds(responseHeaders, payload) {
  const fromPayload = payload?.error?.retry_after ?? payload?.detail?.retry_after ?? payload?.retry_after;
  if (fromPayload !== undefined && fromPayload !== null && Number.isFinite(Number(fromPayload))) {
    return Math.max(0, Math.round(Number(fromPayload)));
  }
  if (responseHeaders && typeof responseHeaders.get === 'function') {
    const rawHeader = responseHeaders.get('retry-after');
    if (rawHeader && /^\d+$/.test(rawHeader.trim())) {
      return Math.max(0, parseInt(rawHeader.trim(), 10));
    }
  }
  return null;
}

function normalizeHttpError(status, payload, responseHeaders = null) {
  const details = payload?.error?.details || (Array.isArray(payload?.detail) ? payload.detail : []);
  const serverMessage = extractDetailMessage(payload);
  const serverCode =
    payload?.error?.code ||
    (payload?.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
      ? payload.detail.code
      : null);
  const reasonCode = extractReasonCode(payload, details);
  const issues = extractIssuesList(payload, details);

  if (status === 401) {
    clearAuthSession();
    const message = serverMessage || 'Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.';
    if (typeof window !== 'undefined' && !isOnLoginPage()) {
      try {
        sessionStorage.setItem('tripwise_auth_notice', message);
      } catch {
        // Ignore storage errors
      }
      window.location.replace(getLoginRedirectPath());
    }
    return new ApiError({ status: 401, code: 'UNAUTHORIZED', message, details });
  }

  if (status === 400 || status === 422) {
    const rawValMsg = extractValidationMessage(payload);
    const err = new ApiError({
      status,
      code: serverCode || (status === 422 ? 'VALIDATION_ERROR' : 'BAD_REQUEST'),
      reasonCode,
      message: sanitizeServerErrorMessage(
        rawValMsg,
        'Không thể tạo lịch trình phù hợp với các ràng buộc hiện tại. Vui lòng điều chỉnh ngân sách, ngày đi hoặc ghi chú rồi thử lại.'
      ),
      details,
      issues
    });
    const dist =
      payload?.detail?.distance_meters ??
      (Array.isArray(details) ? details.find((d) => d?.field === 'distance_meters')?.actual : undefined);
    if (Number.isFinite(Number(dist))) {
      err.distance_meters = Number(dist);
    }
    return err;
  }

  if (status === 403) {
    return new ApiError({
      status: 403,
      code: serverCode || 'FORBIDDEN',
      message: serverMessage || 'Bạn không có quyền thực hiện thao tác này.',
      details
    });
  }

  if (status === 404) {
    return new ApiError({
      status: 404,
      code: serverCode || 'NOT_FOUND',
      message: serverMessage || 'Không tìm thấy dữ liệu hoặc đường dẫn yêu cầu.',
      details
    });
  }

  if (status === 405) {
    return new ApiError({
      status: 405,
      code: serverCode || 'METHOD_NOT_ALLOWED',
      message: serverMessage || 'Máy chủ hiện chưa hỗ trợ thao tác này (HTTP 405).',
      details
    });
  }

  if (status === 409) {
    const conflictData =
      payload?.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
        ? { ...payload.detail }
        : null;
    const conflictCode = serverCode || 'CONFLICT';
    let fallbackMsg = 'Dữ liệu chuyến đi đang có xung đột. Vui lòng tải lại và kiểm tra.';
    if (conflictCode === 'CONCURRENT_MODIFICATION') {
      fallbackMsg = 'Lịch trình đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi lưu.';
    } else if (conflictCode === 'BUDGET_EXCEEDED') {
      fallbackMsg = 'Tổng chi phí và khoản dự trù tối thiểu vượt quá ngân sách chuyến đi.';
    } else if (conflictCode === 'INSUFFICIENT_ACCOMMODATION_CAPACITY') {
      fallbackMsg = 'Sức chứa lưu trú hiện tại chưa đủ cho số lượng thành viên chuyến đi.';
    } else if (conflictCode === 'ALREADY_CHECKED_IN') {
      fallbackMsg = 'Bạn đã check-in tại địa điểm này trước đó rồi.';
    }
    const err = new ApiError({
      status: 409,
      code: conflictCode,
      reasonCode,
      message: serverMessage || fallbackMsg,
      details,
      issues,
      conflictData
    });
    if (conflictData?.budget_summary) {
      err.budget_summary = conflictData.budget_summary;
    }
    if (conflictData?.insufficient_nights) {
      err.insufficient_nights = conflictData.insufficient_nights;
    }
    return err;
  }

  if (status === 429) {
    const retryAfter = parseRetryAfterSeconds(responseHeaders, payload);
    const suffix = retryAfter ? ` (${retryAfter} giây).` : ' ít giây.';
    return new ApiError({
      status: 429,
      code: serverCode || 'RATE_LIMIT_EXCEEDED',
      reasonCode,
      message: serverMessage || `Bạn thao tác quá nhanh, vui lòng thử lại sau${suffix}`,
      details,
      issues,
      retryAfter
    });
  }

  if (status === 503) {
    const retryAfter = parseRetryAfterSeconds(responseHeaders, payload);
    const fallback503 = 'Dịch vụ AI hoặc nhà cung cấp bên ngoài đang tạm quá tải. Vui lòng thử lại sau ít phút.';
    return new ApiError({
      status: 503,
      code: serverCode || 'SERVICE_UNAVAILABLE',
      reasonCode,
      message: sanitizeServerErrorMessage(serverMessage, fallback503),
      details,
      issues,
      retryAfter
    });
  }

  if (status >= 500) {
    const fallback500 = 'Máy chủ TripWise đang tạm bận. Vui lòng thử lại sau ít phút.';
    const detailObj =
      payload?.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
        ? payload.detail
        : null;
    const reasonCode =
      typeof detailObj?.reason_code === 'string' && detailObj.reason_code.trim()
        ? detailObj.reason_code.trim()
        : null;
    const rawHint =
      typeof detailObj?.hint === 'string' && detailObj.hint.trim() ? detailObj.hint.trim() : '';
    const baseMsg = sanitizeServerErrorMessage(serverMessage, fallback500);
    const fullMsg = rawHint ? `${baseMsg} ${sanitizeServerErrorMessage(rawHint, '')}`.trim() : baseMsg;
    const err = new ApiError({
      status,
      code: serverCode || 'INTERNAL_SERVER_ERROR',
      reasonCode,
      message: fullMsg,
      details,
      issues
    });
    return err;
  }

  return new ApiError({
    status,
    code: serverCode || `HTTP_${status}`,
    message: serverMessage || `Yêu cầu thất bại (Mã lỗi ${status}).`,
    details
  });
}

function buildDedupeKey(method, url, serializedBody) {
  return `${method.toUpperCase()}::${url}::${serializedBody || ''}`;
}

/**
 * Hàm gọi HTTP dùng chung với Timeout, Auto Bearer Token và Request Deduplication.
 * @param {string} endpoint - Ví dụ: '/api/v1/auth/login' hoặc '/trips/generate'
 * @param {object} options - { method, body, headers, timeoutMs, auth, dedupe }
 */
export async function apiRequest(endpoint, options = {}) {
  const {
    method = 'GET',
    body = undefined,
    headers = {},
    timeoutMs = isAiEndpoint(endpoint) ? AI_TIMEOUT_MS : DEFAULT_TIMEOUT_MS,
    auth = true,
    dedupe = true,
    signal: externalSignal = undefined
  } = options;

  const upperMethod = method.toUpperCase();
  const url = buildEndpointUrl(endpoint);
  const serializedBody =
    body !== undefined && body !== null
      ? (typeof body === 'string' ? body : JSON.stringify(body))
      : undefined;

  const shouldDedupe = dedupe && ['POST', 'PATCH', 'PUT', 'DELETE'].includes(upperMethod);
  const dedupeKey = shouldDedupe ? buildDedupeKey(upperMethod, url, serializedBody) : null;

  if (dedupeKey && inFlightRequests.has(dedupeKey)) {
    return inFlightRequests.get(dedupeKey);
  }

  const finalHeaders = {
    Accept: 'application/json',
    ...headers
  };

  if (serializedBody !== undefined && !finalHeaders['Content-Type']) {
    finalHeaders['Content-Type'] = 'application/json';
  }

  if (auth) {
    const token = getToken();
    if (token && !finalHeaders.Authorization) {
      finalHeaders.Authorization = `Bearer ${token}`;
    }
  }

  const execute = (async () => {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    let timedOut = false;
    let cancelledByCaller = false;
    const onExternalAbort = () => {
      cancelledByCaller = true;
      if (controller && !controller.signal.aborted) {
        controller.abort();
      }
    };
    if (externalSignal) {
      if (externalSignal.aborted) {
        onExternalAbort();
      } else if (typeof externalSignal.addEventListener === 'function') {
        externalSignal.addEventListener('abort', onExternalAbort, { once: true });
      }
    }
    const timer = controller
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;

    try {
      const response = await fetch(url, {
        method: upperMethod,
        headers: finalHeaders,
        body: serializedBody,
        signal: controller ? controller.signal : undefined
      });

      if (timer) clearTimeout(timer);
      if (externalSignal && typeof externalSignal.removeEventListener === 'function') {
        externalSignal.removeEventListener('abort', onExternalAbort);
      }

      const contentType = response.headers.get('content-type') || '';
      const payload = contentType.includes('application/json')
        ? await response.json().catch(() => null)
        : await response.text().catch(() => null);

      if (!response.ok) {
        throw normalizeHttpError(response.status, payload, response.headers);
      }

      return payload;
    } catch (error) {
      if (timer) clearTimeout(timer);
      if (externalSignal && typeof externalSignal.removeEventListener === 'function') {
        externalSignal.removeEventListener('abort', onExternalAbort);
      }

      if (error instanceof ApiError) {
        throw error;
      }

      if (error && error.name === 'AbortError') {
        if (cancelledByCaller && !timedOut) {
          throw new ApiError({
            status: 499,
            code: 'REQUEST_CANCELLED',
            message: 'Yêu cầu đã được hủy.'
          });
        }
        throw new ApiError({
          status: 408,
          code: 'TIMEOUT',
          message: 'Yêu cầu quá thời gian chờ. Vui lòng kiểm tra kết nối máy chủ và thử lại.'
        });
      }

      throw new ApiError({
        status: 0,
        code: 'NETWORK_ERROR',
        message: 'Không thể kết nối tới máy chủ TripWise. Vui lòng kiểm tra kết nối mạng hoặc địa chỉ IP máy chủ.'
      });
    } finally {
      if (dedupeKey) {
        inFlightRequests.delete(dedupeKey);
      }
    }
  })();

  if (dedupeKey) {
    inFlightRequests.set(dedupeKey, execute);
  }

  return execute;
}

export const apiClient = {
  request: apiRequest,
  get: (endpoint, options = {}) => apiRequest(endpoint, { ...options, method: 'GET' }),
  post: (endpoint, body, options = {}) => apiRequest(endpoint, { ...options, method: 'POST', body }),
  put: (endpoint, body, options = {}) => apiRequest(endpoint, { ...options, method: 'PUT', body }),
  patch: (endpoint, body, options = {}) => apiRequest(endpoint, { ...options, method: 'PATCH', body }),
  delete: (endpoint, options = {}) => apiRequest(endpoint, { ...options, method: 'DELETE' }),
  getInFlightCount: () => inFlightRequests.size
};
