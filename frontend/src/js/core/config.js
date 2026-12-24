/**
 * // Đường dẫn: frontend/src/js/core/config.js
 * TripWise - Environment & API Configuration (Vite + Capacitor Android)
 * Hỗ trợ cấu hình linh hoạt IP LAN / Domain qua .env hoặc localStorage override
 * để chạy mượt trên Web Dev, Vite Preview, Android Emulator và thiết bị Android thật.
 */

export const API_PREFIX = '/api/v1';
export const DEFAULT_TIMEOUT_MS = 10000;
export const MANUAL_EDIT_TIMEOUT_MS = 30000;
export const AI_TIMEOUT_MS = 65000;

/**
 * Khóa cấu hình kết nối môi trường — ĐƯỢC GIỮ LẠI khi logout / đổi tài khoản / xóa tài khoản.
 */
export const CONFIG_STORAGE_KEYS = {
  API_BASE_URL: 'tripwise_api_base_url',
  USE_MOCK_API: 'tripwise_use_mock_api'
};

/**
 * Khóa phiên đăng nhập & dữ liệu cá nhân theo từng tài khoản — PHẢI XÓA SẠCH khi logout / đăng ký mới / đổi tài khoản.
 */
export const USER_SESSION_KEYS = {
  TOKEN: 'tripwise_token',
  USER: 'tripwise_user',
  ACTIVE_USER_ID: 'tripwise_active_user_id',
  LEGACY_LOGGED_IN: 'isLoggedIn'
};

export const USER_DATA_EXACT_KEYS = [
  'tripwise_current_draft',
  'tripwise_active_trip',
  'tripwise_trips_history',
  'tripwise_active_plan',
  'tripwise_trips_empty',
  'tripwise_checkins_v1',
  'tripwise_group_invites_v1',
  'tripwise_notifications_v1',
  'tripwise_loved_places_v1',
  'tripwise_mock_gps_label',
  'tripwise_mock_gps_coords',
  'tripwise_register_draft_v1',
  'tripwise_pw_reset_tx_v1',
  'tripwise_pw_pending_style_v1',
  'activeTripProposalApplied'
];

export const USER_DATA_PREFIXES = [
  'tripwise_expenses_v1_',
  'tripwise_settlements_v1_',
  'tripwise_checklist_',
  'tripwise_user_data_'
];

export const STORAGE_KEYS = {
  ...CONFIG_STORAGE_KEYS,
  TOKEN: USER_SESSION_KEYS.TOKEN,
  USER: USER_SESSION_KEYS.USER,
  ACTIVE_USER_ID: USER_SESSION_KEYS.ACTIVE_USER_ID
};

const AI_ENDPOINT_PATTERNS = ['/generate', '/replan-feedback', '/replan', '/suggest', '/resolve-conflict', '/assistant'];

function readEnv(key) {
  try {
    if (typeof import.meta !== 'undefined' && import.meta.env && key in import.meta.env) {
      return import.meta.env[key];
    }
  } catch {
    // Ignore when executed outside Vite
  }
  if (typeof window !== 'undefined' && window.__ENV__ && key in window.__ENV__) {
    return window.__ENV__[key];
  }
  return undefined;
}

function isAndroidNativeRuntime() {
  try {
    if (typeof window !== 'undefined' && window.Capacitor) {
      if (typeof window.Capacitor.getPlatform === 'function') {
        return window.Capacitor.getPlatform() === 'android';
      }
      if (typeof window.Capacitor.isNativePlatform === 'function') {
        return window.Capacitor.isNativePlatform();
      }
    }
  } catch {
    // Fallback to web
  }
  return false;
}

function normalizeBaseUrl(rawUrl) {
  return String(rawUrl || '')
    .trim()
    .replace(/\/+$/, '')
    .replace(/\/api\/v1$/i, '')
    .replace(/\/api$/i, '');
}

/**
 * Lấy Base URL của Backend FastAPI theo thứ tự ưu tiên:
 * 1. localStorage('tripwise_api_base_url') -> dễ đổi IP LAN khi test máy Android thật
 * 2. import.meta.env.VITE_API_BASE_URL (.env)
 * 3. Fallback: http://10.0.2.2:8000 (Android Emulator) hoặc http://localhost:8000 (Web)
 */
export function getApiBaseUrl() {
  try {
    const override = typeof localStorage !== 'undefined'
      ? localStorage.getItem(STORAGE_KEYS.API_BASE_URL)
      : null;
    if (override && override.trim()) {
      return normalizeBaseUrl(override);
    }
  } catch {
    // Ignore storage access errors
  }

  const envUrl = readEnv('VITE_API_BASE_URL');
  if (envUrl && String(envUrl).trim()) {
    return normalizeBaseUrl(envUrl);
  }

  return isAndroidNativeRuntime() ? 'http://10.0.2.2:8000' : 'http://127.0.0.1:8000';
}

export function setApiBaseUrl(url) {
  if (typeof localStorage === 'undefined') return;
  const cleaned = normalizeBaseUrl(url);
  if (!cleaned) {
    localStorage.removeItem(STORAGE_KEYS.API_BASE_URL);
  } else {
    localStorage.setItem(STORAGE_KEYS.API_BASE_URL, cleaned);
  }
}

/**
 * Xác định có đang bật chế độ Mock API hay không.
 * - Khi build/chạy với VITE_USE_MOCK_API=false (hoặc '0'): ép chạy Real API Mode,
 *   KHÔNG cho phép localStorage('tripwise_use_mock_api'='true') cũ ghi đè nhầm sang Mock.
 * - Khi build production mà không đặt rõ VITE_USE_MOCK_API=true: luôn chạy Real API Mode.
 * - Mặc định toàn hệ thống là Real API Mode (false); chỉ bật Mock khi cấu hình tường minh.
 */
export function isMockApiEnabled() {
  const envFlag = readEnv('VITE_USE_MOCK_API') ?? readEnv('VITE_ENABLE_MOCK');
  const envStr = envFlag !== undefined && envFlag !== null ? String(envFlag).trim().toLowerCase() : '';
  const envExplicitFalse = envStr === 'false' || envStr === '0';
  const envExplicitTrue = envStr === 'true' || envStr === '1';

  if (envExplicitFalse) {
    return false;
  }

  // Production builds never accidentally fall back to mock data via stale localStorage.
  const isProdBuild = Boolean(readEnv('PROD')) || String(readEnv('VITE_APP_ENV') || '').trim().toLowerCase() === 'production';
  if (isProdBuild && !envExplicitTrue) {
    return false;
  }

  try {
    if (typeof localStorage !== 'undefined') {
      const override = localStorage.getItem(STORAGE_KEYS.USE_MOCK_API);
      if (override === 'true') return true;
      if (override === 'false') return false;
    }
  } catch {
    // Ignore storage errors
  }

  if (envExplicitTrue) {
    return true;
  }

  return false;
}

export function setMockApiEnabled(enabled) {
  if (typeof localStorage === 'undefined') return;
  localStorage.setItem(STORAGE_KEYS.USE_MOCK_API, enabled ? 'true' : 'false');
}

export function isAiEndpoint(endpoint = '') {
  const lower = String(endpoint).toLowerCase();
  return AI_ENDPOINT_PATTERNS.some((pattern) => lower.includes(pattern));
}

export function buildEndpointUrl(endpoint = '') {
  if (/^https?:\/\//i.test(endpoint)) {
    return endpoint;
  }
  const base = getApiBaseUrl();
  const normalizedPath = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
  if (normalizedPath.startsWith(API_PREFIX)) {
    return `${base}${normalizedPath}`;
  }
  return `${base}${API_PREFIX}${normalizedPath}`;
}

export function getConnectionConfig() {
  const apiBaseUrl = getApiBaseUrl();
  const isAndroid = isAndroidNativeRuntime();
  return {
    runtime: isAndroid ? 'android-capacitor' : 'web',
    apiBaseUrl,
    isHttps: /^https:\/\//i.test(apiBaseUrl),
    isEmulatorDefault: apiBaseUrl === 'http://10.0.2.2:8000',
    useMockApi: isMockApiEnabled()
  };
}

export const CONFIG = {
  API_PREFIX,
  DEFAULT_TIMEOUT_MS,
  AI_TIMEOUT_MS,
  STORAGE_KEYS,
  getApiBaseUrl,
  setApiBaseUrl,
  isMockApiEnabled,
  setMockApiEnabled,
  isAiEndpoint,
  buildEndpointUrl,
  getConnectionConfig
};

if (typeof window !== 'undefined') {
  window.TripWiseConfig = CONFIG;
}
