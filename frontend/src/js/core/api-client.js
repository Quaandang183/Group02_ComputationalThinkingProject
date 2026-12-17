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
  constructor({ status = 0, code = 'UNKNOWN_ERROR', message = 'Đã xảy ra lỗi không xác định.', details = [], retryAfter = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
    this.retryAfter = retryAfter;
  }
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

function normalizeHttpError(status, payload) {
  const details = payload?.error?.details || (Array.isArray(payload?.detail) ? payload.detail : []);
  const serverMessage = extractDetailMessage(payload);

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
    const serverCode = payload?.error?.code || (payload?.detail && typeof payload.detail === 'object' ? payload.detail.code : null);
    const err = new ApiError({
      status,
      code: serverCode || (status === 422 ? 'VALIDATION_ERROR' : 'BAD_REQUEST'),
      message: extractValidationMessage(payload),
      details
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
      code: 'FORBIDDEN',
      message: serverMessage || 'Bạn không có quyền thực hiện thao tác này.',
      details
    });
  }

  if (status === 404) {
    return new ApiError({
      status: 404,
      code: 'NOT_FOUND',
      message: serverMessage || 'Không tìm thấy dữ liệu hoặc đường dẫn yêu cầu.',
      details
    });
  }

  if (status === 405) {
    return new ApiError({
      status: 405,
      code: 'METHOD_NOT_ALLOWED',
      message: serverMessage || 'Máy chủ hiện chưa hỗ trợ thao tác này (HTTP 405).',
      details
    });
  }

  if (status === 429) {
    const retryAfter = payload?.error?.retry_after ?? payload?.retry_after ?? null;
    const suffix = retryAfter ? ` (${retryAfter} giây).` : ' ít giây.';
    return new ApiError({
      status: 429,
      code: 'RATE_LIMIT_EXCEEDED',
      message: serverMessage || `Bạn thao tác quá nhanh, vui lòng thử lại sau${suffix}`,
      details,
      retryAfter
    });
  }

  if (status >= 500) {
    return new ApiError({
      status,
      code: 'INTERNAL_SERVER_ERROR',
      message: serverMessage || 'Máy chủ TripWise đang tạm bận. Vui lòng thử lại sau ít phút.',
      details
    });
  }

  return new ApiError({
    status,
    code: payload?.error?.code || `HTTP_${status}`,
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
    dedupe = true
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
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;

    try {
      const response = await fetch(url, {
        method: upperMethod,
        headers: finalHeaders,
        body: serializedBody,
        signal: controller ? controller.signal : undefined
      });

      if (timer) clearTimeout(timer);

      const contentType = response.headers.get('content-type') || '';
      const payload = contentType.includes('application/json')
        ? await response.json().catch(() => null)
        : await response.text().catch(() => null);

      if (!response.ok) {
        throw normalizeHttpError(response.status, payload);
      }

      return payload;
    } catch (error) {
      if (timer) clearTimeout(timer);

      if (error instanceof ApiError) {
        throw error;
      }

      if (error && error.name === 'AbortError') {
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
