/**
 * // Đường dẫn: frontend/src/js/core/auth-storage.js
 * TripWise - Auth Session, User-Scoped Cache Isolation, Auth Guard & Safe Rendering Helpers
 * Phân tách rõ khóa cấu hình kết nối (API_BASE_URL, USE_MOCK_API) khỏi dữ liệu phiên & cache theo tài khoản.
 */

import {
  STORAGE_KEYS,
  CONFIG_STORAGE_KEYS,
  USER_SESSION_KEYS,
  USER_DATA_EXACT_KEYS,
  USER_DATA_PREFIXES,
  isMockApiEnabled
} from './config.js';

const PRESERVED_CONFIG_KEY_SET = new Set(Object.values(CONFIG_STORAGE_KEYS));

/**
 * Escape chuỗi người dùng nhập trước khi chèn vào HTML để chống XSS.
 */
export function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Kiểm tra & chuẩn hóa URL ảnh an toàn (chỉ cho phép http://, https:// hoặc đường dẫn nội bộ hợp lệ).
 * Chặn tuyệt đối javascript:, vbscript:, data:text/html hoặc ký tự injection.
 */
export function sanitizeImageUrl(url, fallbackUrl = '../../images/avatars/avatar.png') {
  const raw = String(url ?? '').trim();
  if (!raw) return fallbackUrl;
  if (/[\u0000-\u001F\u007F"'<>]/.test(raw)) return fallbackUrl;

  const lower = raw.toLowerCase();
  if (
    lower.startsWith('javascript:') ||
    lower.startsWith('vbscript:') ||
    lower.startsWith('file:')
  ) {
    return fallbackUrl;
  }

  if (lower.startsWith('data:')) {
    // Chỉ cho phép ảnh raster base64 an toàn (chặn data:text/html, data:image/svg+xml, v.v.)
    if (/^data:image\/(png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(raw)) {
      return raw;
    }
    return fallbackUrl;
  }

  if (/^https?:\/\//i.test(raw)) {
    try {
      const parsed = new URL(raw);
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        return parsed.href;
      }
      return fallbackUrl;
    } catch {
      return fallbackUrl;
    }
  }

  // Cho phép đường dẫn tài nguyên nội bộ tương đối / tuyệt đối trong app
  if (/^(\.\.\/|\.\/|\/|images\/|assets\/|src\/)/i.test(raw)) {
    return raw;
  }

  return fallbackUrl;
}

/**
 * Lấy định danh chuẩn hóa của 1 tài khoản để so sánh khi chuyển đổi phiên.
 */
export function getUserIdentityKey(user) {
  if (!user || typeof user !== 'object') return '';
  const id = String(user.user_id || user.id || '').trim();
  const email = String(user.email || '').trim().toLowerCase();
  if (id && email) return `${id}::${email}`;
  return id || email;
}

export function getStoredActiveUserId() {
  try {
    if (typeof localStorage === 'undefined') return '';
    return String(localStorage.getItem(USER_SESSION_KEYS.ACTIVE_USER_ID) || '').trim();
  } catch {
    return '';
  }
}

export function getToken() {
  try {
    if (typeof localStorage === 'undefined') return null;
    const token = localStorage.getItem(STORAGE_KEYS.TOKEN);
    return token && token.trim() ? token.trim() : null;
  } catch {
    return null;
  }
}

export function getCurrentUser() {
  try {
    if (typeof localStorage === 'undefined') return null;
    const raw = localStorage.getItem(STORAGE_KEYS.USER);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch {
    return null;
  }
}

function removeUserScopedKeysFromStorage(storage) {
  if (!storage) return;
  try {
    const keysToDelete = new Set(USER_DATA_EXACT_KEYS);
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (!key || PRESERVED_CONFIG_KEY_SET.has(key)) continue;
      if (USER_DATA_PREFIXES.some((prefix) => key.startsWith(prefix))) {
        keysToDelete.add(key);
      }
    }
    keysToDelete.forEach((key) => {
      if (!PRESERVED_CONFIG_KEY_SET.has(key)) {
        storage.removeItem(key);
      }
    });
  } catch (err) {
    console.warn('[auth-storage] Không thể xóa cache dữ liệu người dùng:', err);
  }
}

/**
 * Xóa sạch toàn bộ cache nghiệp vụ của tài khoản cũ (chuyến đi, draft, lịch sử, nhóm, check-in, thông báo, chi tiêu)
 * nhưng GIỮ NGUYÊN cấu hình kết nối (tripwise_api_base_url, tripwise_use_mock_api).
 */
export function clearUserDataCache() {
  if (typeof localStorage !== 'undefined') {
    removeUserScopedKeysFromStorage(localStorage);
  }
  if (typeof sessionStorage !== 'undefined') {
    removeUserScopedKeysFromStorage(sessionStorage);
  }
}

/**
 * Lưu phiên đăng nhập mới.
 * Nếu phát hiện đăng ký tài khoản mới (forceResetCache) hoặc đổi sang tài khoản khác (khác user_id/email),
 * tự động xóa sạch toàn bộ cache chuyến đi/nhóm/chi tiêu/thông báo/check-in của tài khoản trước đó.
 */
export function setAuthSession({ access_token, token, user, forceResetCache = false } = {}) {
  try {
    if (typeof localStorage === 'undefined') return;

    const prevUser = getCurrentUser();
    const prevIdentity = getUserIdentityKey(prevUser) || getStoredActiveUserId();
    const nextIdentity = getUserIdentityKey(user);

    const switchedAccount = Boolean(
      forceResetCache ||
      (prevIdentity && nextIdentity && prevIdentity !== nextIdentity) ||
      (!prevIdentity && nextIdentity)
    );

    if (switchedAccount) {
      clearUserDataCache();
    }

    const finalToken = access_token || token;
    if (finalToken) {
      localStorage.setItem(STORAGE_KEYS.TOKEN, String(finalToken));
    }
    if (user && typeof user === 'object') {
      localStorage.setItem(STORAGE_KEYS.USER, JSON.stringify(user));
    }
    if (nextIdentity) {
      localStorage.setItem(USER_SESSION_KEYS.ACTIVE_USER_ID, nextIdentity);
    }
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(USER_SESSION_KEYS.LEGACY_LOGGED_IN, 'true');
    }
  } catch (err) {
    console.warn('[auth-storage] Không thể lưu phiên đăng nhập:', err);
  }
}

export function updateStoredUser(partialUser = {}) {
  if (!partialUser || typeof partialUser !== 'object') return getCurrentUser();
  const existing = getCurrentUser() || {};
  const merged = {
    ...existing,
    ...partialUser,
    preferences: {
      ...(existing.preferences || {}),
      ...(partialUser.preferences || {})
    },
    stats: {
      ...(existing.stats || {}),
      ...(partialUser.stats || {})
    }
  };
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_KEYS.USER, JSON.stringify(merged));
      const identity = getUserIdentityKey(merged);
      if (identity) {
        localStorage.setItem(USER_SESSION_KEYS.ACTIVE_USER_ID, identity);
      }
    }
  } catch (err) {
    console.warn('[auth-storage] Không thể cập nhật user:', err);
  }
  return merged;
}

/**
 * Xóa sạch phiên đăng nhập VÀ toàn bộ cache dữ liệu cá nhân của tài khoản hiện tại.
 * Giữ nguyên cấu hình kết nối (tripwise_api_base_url, tripwise_use_mock_api).
 */
export function clearAuthSession() {
  clearUserDataCache();
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.removeItem(USER_SESSION_KEYS.TOKEN);
      localStorage.removeItem(USER_SESSION_KEYS.USER);
      localStorage.removeItem(USER_SESSION_KEYS.ACTIVE_USER_ID);
    }
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem(USER_SESSION_KEYS.LEGACY_LOGGED_IN);
    }
  } catch (err) {
    console.warn('[auth-storage] Không thể xóa phiên đăng nhập:', err);
  }
}

export function isAuthenticated() {
  return Boolean(getToken());
}

export function getLoginPageUrl() {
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

/**
 * Auth Guard bảo vệ các màn hình yêu cầu đăng nhập.
 * Ở Real API Mode (hoặc khi enforceInMock=true), nếu thiếu token sẽ xóa cache, lưu thông báo và điều hướng về login.html.
 * @returns {boolean} true nếu hợp lệ và được phép tiếp tục render; false nếu đã chuyển hướng.
 */
export function requireAuth({
  redirect = true,
  enforceInMock = false,
  notice = 'Vui lòng đăng nhập để tiếp tục sử dụng TripWise.'
} = {}) {
  if (isMockApiEnabled() && !enforceInMock) {
    return true;
  }

  if (isAuthenticated()) {
    return true;
  }

  clearAuthSession();
  if (typeof window !== 'undefined' && redirect) {
    const pathname = window.location.pathname.replace(/\\/g, '/').toLowerCase();
    if (!pathname.endsWith('/login.html') && !pathname.endsWith('/register.html') && !pathname.endsWith('/intro.html')) {
      try {
        sessionStorage.setItem('tripwise_auth_notice', notice);
      } catch {
        // Ignore storage errors
      }
      window.location.replace(getLoginPageUrl());
    }
  }
  return false;
}
