/**
 * // Đường dẫn: frontend/src/js/services/auth.service.js
 * TripWise - Authentication Service (Cô lập dữ liệu theo tài khoản, chuẩn hóa Real API Mode)
 */

import { apiRequest, ApiError } from '../core/api-client.js';
import { isMockApiEnabled } from '../core/config.js';
import {
  getToken,
  getCurrentUser,
  setAuthSession,
  updateStoredUser,
  clearAuthSession,
  clearUserDataCache,
  isAuthenticated,
  sanitizeImageUrl
} from '../core/auth-storage.js';
import { MOCK_USER, MOCK_AUTH_RESPONSE } from './mock-data.js';
import { groupService } from './group.service.js';
import { isNativeAndroid } from '../native/platform.js';
import { OAUTH_DEEP_LINK_CALLBACK_URI } from '../native/capacitor-bridge.js';

const DEFAULT_AVATAR_URL = '../../images/avatars/avatar.png';

function normalizeUserProfile(rawUser = {}, { useMockDefaults = isMockApiEnabled() } = {}) {
  const safeRaw = rawUser && typeof rawUser === 'object' ? rawUser : {};

  if (!useMockDefaults) {
    const userId = String(safeRaw.user_id || safeRaw.id || '').trim();
    const email = String(safeRaw.email || '').trim();
    const fullName = String(safeRaw.full_name || safeRaw.name || '').trim();
    return {
      ...safeRaw,
      user_id: userId,
      id: userId,
      full_name: fullName,
      email,
      bio: typeof safeRaw.bio === 'string' ? safeRaw.bio : '',
      avatar_url: sanitizeImageUrl(safeRaw.avatar_url, DEFAULT_AVATAR_URL),
      preferences: safeRaw.preferences && typeof safeRaw.preferences === 'object' ? { ...safeRaw.preferences } : {},
      stats: safeRaw.stats && typeof safeRaw.stats === 'object' ? { ...safeRaw.stats } : {}
    };
  }

  const userId = safeRaw.user_id || safeRaw.id || MOCK_USER.user_id;
  return {
    ...MOCK_USER,
    ...safeRaw,
    user_id: userId,
    id: userId,
    full_name: safeRaw.full_name || safeRaw.name || MOCK_USER.full_name,
    email: safeRaw.email || MOCK_USER.email,
    avatar_url: sanitizeImageUrl(safeRaw.avatar_url || MOCK_USER.avatar_url, DEFAULT_AVATAR_URL),
    preferences: {
      ...(MOCK_USER.preferences || {}),
      ...(safeRaw.preferences || {})
    },
    stats: {
      ...(MOCK_USER.stats || {}),
      ...(safeRaw.stats || {})
    }
  };
}

function markEmptyTripsForNewMockAccount() {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('tripwise_trips_empty', 'true');
      localStorage.setItem('tripwise_trips_history', '[]');
    }
  } catch {
    // Ignore storage errors
  }
}

const MOCK_RESET_PASSWORDS_KEY = 'tripwise_mock_reset_passwords_v1';
const MOCK_RESET_TX_KEY = 'tripwise_pw_reset_tx_v1';

function readMockResetPasswords() {
  try {
    if (typeof localStorage === 'undefined') return {};
    const parsed = JSON.parse(localStorage.getItem(MOCK_RESET_PASSWORDS_KEY) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveMockResetPassword(contact, newPassword) {
  try {
    if (typeof localStorage === 'undefined') return;
    const key = String(contact || '').trim().toLowerCase();
    if (!key) return;
    const map = readMockResetPasswords();
    map[key] = newPassword;
    localStorage.setItem(MOCK_RESET_PASSWORDS_KEY, JSON.stringify(map));
  } catch {
    // Ignore storage errors
  }
}

function simulateDelay(ms = 320) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const ALLOWED_BACKEND_PREF_LANGUAGES = new Set(['vi-VN', 'en-US', 'vi', 'en']);
const ALLOWED_BACKEND_PREF_CURRENCIES = new Set(['VND', 'USD']);
const BUDGET_LEVEL_MAP = {
  budget: 'Tiết kiệm',
  'tiết kiệm': 'Tiết kiệm',
  mid_range: 'Trung bình',
  'trung bình': 'Trung bình',
  luxury: 'Thoải mái',
  'thoải mái': 'Thoải mái'
};

export function sanitizePreferencesForBackend(rawPrefs) {
  if (!rawPrefs || typeof rawPrefs !== 'object') return null;
  const out = {};
  const cleanList = (arr) =>
    Array.from(
      new Set(
        (Array.isArray(arr) ? arr : [])
          .map((item) => String(item ?? '').trim())
          .filter((s) => s.length > 0 && s.length <= 80)
      )
    ).slice(0, 20);

  if (Array.isArray(rawPrefs.travel_styles)) {
    out.travel_styles = cleanList(rawPrefs.travel_styles);
  } else if (Array.isArray(rawPrefs.interests)) {
    out.travel_styles = cleanList(rawPrefs.interests);
  }
  if (Array.isArray(rawPrefs.food_preferences)) {
    out.food_preferences = cleanList(rawPrefs.food_preferences);
  }
  if (Array.isArray(rawPrefs.disliked_tags)) {
    out.disliked_tags = cleanList(rawPrefs.disliked_tags);
  }
  const rawBudget = rawPrefs.budget_level || rawPrefs.daily_budget || rawPrefs.budget_tier;
  if (typeof rawBudget === 'string' && rawBudget.trim()) {
    const mapped = BUDGET_LEVEL_MAP[rawBudget.trim().toLowerCase()] || rawBudget.trim().slice(0, 50);
    out.budget_level = mapped;
  }
  if (typeof rawPrefs.language === 'string' && ALLOWED_BACKEND_PREF_LANGUAGES.has(rawPrefs.language.trim())) {
    out.language = rawPrefs.language.trim();
  }
  if (typeof rawPrefs.currency === 'string' && ALLOWED_BACKEND_PREF_CURRENCIES.has(rawPrefs.currency.trim())) {
    out.currency = rawPrefs.currency.trim();
  }
  return Object.keys(out).length > 0 ? out : null;
}

function isBackendSafeAvatarUrl(url) {
  const s = String(url || '').trim();
  if (!s || s.length > 1000) return false;
  if (/^https?:\/\//i.test(s)) return true;
  return /^(?:\.\.\/\.\.\/images\/avatars\/|\/images\/avatars\/|images\/avatars\/)[A-Za-z0-9._-]+\.(?:png|jpe?g|webp|gif|svg)$/i.test(s);
}

export const authService = {
  /**
   * Đăng nhập tài khoản (POST /api/v1/auth/login)
   */
  async login(email, password) {
    const cleanEmail = String(email || '').trim();
    const cleanPassword = String(password || '');

    if (!cleanEmail || !cleanPassword) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Vui lòng nhập đầy đủ email/tên đăng nhập và mật khẩu.'
      });
    }

    if (isMockApiEnabled()) {
      await simulateDelay(320);

      const mockPwdMap = readMockResetPasswords();
      const customPwd = mockPwdMap[cleanEmail.toLowerCase()];
      const isPasswordInvalid = customPwd
        ? cleanPassword !== customPwd
        : (cleanPassword === 'wrong' || cleanPassword === '000000');

      if (isPasswordInvalid) {
        throw new ApiError({
          status: 401,
          code: 'UNAUTHORIZED',
          message: 'Email hoặc mật khẩu không chính xác. Vui lòng thử lại.'
        });
      }

      const existing = getCurrentUser();
      const isSameEmail = Boolean(
        existing && existing.email && existing.email.toLowerCase() === cleanEmail.toLowerCase()
      );
      const isDefaultDemoEmail = cleanEmail.toLowerCase() === MOCK_USER.email.toLowerCase();

      const derivedName = isSameEmail
        ? existing.full_name
        : isDefaultDemoEmail
          ? MOCK_USER.full_name
          : (cleanEmail.includes('@') ? cleanEmail.split('@')[0] : cleanEmail);

      const user = isDefaultDemoEmail
        ? {
            ...MOCK_USER,
            ...(isSameEmail ? existing : {}),
            email: MOCK_USER.email,
            full_name: derivedName
          }
        : {
            user_id: isSameEmail && existing.user_id ? existing.user_id : `usr_${cleanEmail.toLowerCase().replace(/[^a-z0-9]/g, '_')}`,
            id: isSameEmail && existing.user_id ? existing.user_id : `usr_${cleanEmail.toLowerCase().replace(/[^a-z0-9]/g, '_')}`,
            email: cleanEmail,
            full_name: derivedName,
            bio: isSameEmail && existing.bio ? existing.bio : '',
            avatar_url: DEFAULT_AVATAR_URL,
            created_at: new Date().toISOString(),
            preferences: isSameEmail && existing.preferences ? existing.preferences : { travel_styles: [] },
            stats: isSameEmail && existing.stats ? existing.stats : { total_trips: 0, active_trips: 0, saved_places: 0, checkins: 0 }
          };

      const session = {
        ...MOCK_AUTH_RESPONSE,
        access_token: `${MOCK_AUTH_RESPONSE.access_token}_${Date.now()}`,
        user
      };

      setAuthSession({ ...session, forceResetCache: !isSameEmail });
      if (!isDefaultDemoEmail && !isSameEmail) {
        markEmptyTripsForNewMockAccount();
      } else if (isDefaultDemoEmail) {
        groupService.syncOwnerFromUser(user);
      }
      return session;
    }

    const response = await apiRequest('/api/v1/auth/login', {
      method: 'POST',
      body: { email: cleanEmail, password: cleanPassword },
      auth: false
    });

    if (response?.user) {
      response.user = normalizeUserProfile(response.user, { useMockDefaults: false });
    }
    setAuthSession(response);
    return response;
  },

  /**
   * Đăng ký tài khoản mới (POST /api/v1/auth/register)
   * Luôn xóa sạch cache của tài khoản cũ để tài khoản mới bắt đầu trắng 0 chuyến đi demo.
   */
  async register({ full_name, email, password, bio = '' } = {}) {
    const cleanName = String(full_name || '').trim();
    const cleanEmail = String(email || '').trim();
    const cleanPassword = String(password || '');
    const cleanBio = String(bio || '').trim();

    if (!cleanName || !cleanEmail || !cleanPassword) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Vui lòng điền đầy đủ họ tên, email và mật khẩu.'
      });
    }

    if (isMockApiEnabled()) {
      await simulateDelay(360);

      const newUserId = `usr_${Date.now()}`;
      const user = {
        user_id: newUserId,
        id: newUserId,
        full_name: cleanName,
        email: cleanEmail,
        bio: cleanBio,
        avatar_url: DEFAULT_AVATAR_URL,
        created_at: new Date().toISOString(),
        preferences: {
          travel_styles: [],
          language: 'vi-VN',
          currency: 'VND'
        },
        stats: {
          total_trips: 0,
          active_trips: 0,
          saved_places: 0,
          checkins: 0
        }
      };

      const session = {
        ...MOCK_AUTH_RESPONSE,
        access_token: `${MOCK_AUTH_RESPONSE.access_token}_${Date.now()}`,
        user
      };

      setAuthSession({ ...session, forceResetCache: true });
      markEmptyTripsForNewMockAccount();
      return session;
    }

    const response = await apiRequest('/api/v1/auth/register', {
      method: 'POST',
      body: {
        full_name: cleanName,
        email: cleanEmail,
        password: cleanPassword
      },
      auth: false
    });

    if (response?.user) {
      response.user = normalizeUserProfile(
        {
          ...response.user,
          ...(cleanBio ? { bio: cleanBio } : {})
        },
        { useMockDefaults: false }
      );
    }

    setAuthSession({ ...response, forceResetCache: true });
    return response;
  },

  /**
   * Đồng bộ thông tin user hiện tại (GET /api/v1/auth/me)
   * Real API Mode: không tự fallback sang MOCK_USER khi thiếu token hoặc API lỗi.
   */
  async fetchMe() {
    const cachedUser = getCurrentUser();

    if (isMockApiEnabled()) {
      if (cachedUser) {
        const mergedUser = normalizeUserProfile(cachedUser, { useMockDefaults: false });
        if (isAuthenticated()) {
          updateStoredUser(mergedUser);
        }
        return mergedUser;
      }
      return normalizeUserProfile(MOCK_USER, { useMockDefaults: true });
    }

    if (!getToken()) {
      throw new ApiError({
        status: 401,
        code: 'UNAUTHORIZED',
        message: 'Phiên đăng nhập chưa hợp lệ. Vui lòng đăng nhập lại.'
      });
    }

    const user = await apiRequest('/api/v1/auth/me', {
      method: 'GET',
      auth: true
    });

    if (user && typeof user === 'object') {
      const normalized = normalizeUserProfile(user, { useMockDefaults: false });
      const prev = getCurrentUser();
      if (
        prev &&
        ((prev.user_id && normalized.user_id && prev.user_id !== normalized.user_id) ||
          (prev.email && normalized.email && prev.email.toLowerCase() !== normalized.email.toLowerCase()))
      ) {
        clearUserDataCache();
      }
      updateStoredUser(normalized);
      return normalized;
    }
    return null;
  },

  /**
   * Cập nhật thông tin hồ sơ & sở thích du lịch (PUT /api/v1/auth/me)
   * Real API Mode: TUYỆT ĐỐI không fallback cục bộ hay báo thành công giả khi Backend trả 401/403/404/405/422 hoặc lỗi mạng.
   */
  async updateProfile(payload = {}) {
    const patch = {};
    if (typeof payload.full_name === 'string' && payload.full_name.trim()) {
      patch.full_name = payload.full_name.trim();
    }
    if (typeof payload.email === 'string' && payload.email.trim()) {
      patch.email = payload.email.trim();
    }
    if (typeof payload.bio === 'string') {
      patch.bio = payload.bio.trim();
    }
    if (typeof payload.avatar_url === 'string' && payload.avatar_url.trim()) {
      patch.avatar_url = sanitizeImageUrl(payload.avatar_url.trim(), DEFAULT_AVATAR_URL);
    }
    if (payload.preferences && typeof payload.preferences === 'object') {
      patch.preferences = payload.preferences;
    }

    if (patch.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(patch.email)) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Địa chỉ email chưa đúng định dạng.'
      });
    }

    if (!isMockApiEnabled()) {
      if (!getToken()) {
        throw new ApiError({
          status: 401,
          code: 'UNAUTHORIZED',
          message: 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.'
        });
      }

      const current = getCurrentUser();
      const currentEmail = String(current?.email || '').trim().toLowerCase();
      const apiPatch = {};
      if (patch.full_name) apiPatch.full_name = patch.full_name;
      if (patch.email && patch.email.toLowerCase() !== currentEmail) {
        apiPatch.email = patch.email;
        if (typeof payload.current_password === 'string' && payload.current_password) {
          apiPatch.current_password = payload.current_password;
        }
      }
      if (patch.bio !== undefined) apiPatch.bio = patch.bio;
      if (patch.avatar_url && isBackendSafeAvatarUrl(patch.avatar_url)) {
        apiPatch.avatar_url = patch.avatar_url;
      }
      if (patch.preferences) {
        const backendPrefs = sanitizePreferencesForBackend(patch.preferences);
        if (backendPrefs) {
          apiPatch.preferences = backendPrefs;
        }
      }

      try {
        const remote = await apiRequest('/api/v1/auth/me', {
          method: 'PUT',
          body: apiPatch,
          auth: true
        });
        const mergedPrefs = {
          ...(patch.preferences || {}),
          ...(remote?.preferences || {})
        };
        const merged = normalizeUserProfile(
          {
            ...(remote || {}),
            ...(patch.avatar_url && !apiPatch.avatar_url ? { avatar_url: patch.avatar_url } : {}),
            preferences: mergedPrefs
          },
          { useMockDefaults: false }
        );
        updateStoredUser(merged);
        groupService.syncOwnerFromUser(merged);
        return merged;
      } catch (err) {
        if (err?.status === 404 || err?.status === 405) {
          throw new ApiError({
            status: err.status,
            code: err.code || 'METHOD_NOT_ALLOWED',
            message: 'Máy chủ hiện chưa hỗ trợ cập nhật hồ sơ (PUT /api/v1/auth/me). Thay đổi chưa được lưu.'
          });
        }
        throw err;
      }
    }

    await simulateDelay(240);
    const updated = normalizeUserProfile(updateStoredUser(patch), { useMockDefaults: false });
    updateStoredUser(updated);
    groupService.syncOwnerFromUser(updated);
    return updated;
  },

  /**
   * Xóa tài khoản vĩnh viễn (DELETE /api/v1/auth/me)
   * Real API Mode: TUYỆT ĐỐI không xóa cache/chuyển trang giả nếu Backend trả 401/403/404/405/422 hoặc lỗi mạng.
   */
  async deleteAccount(payload = {}) {
    if (!isMockApiEnabled()) {
      if (!getToken()) {
        throw new ApiError({
          status: 401,
          code: 'UNAUTHORIZED',
          message: 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.'
        });
      }

      try {
        await apiRequest('/api/v1/auth/me', {
          method: 'DELETE',
          body: {
            reason: payload?.reason || 'user_requested',
            password: payload?.password || ''
          },
          auth: true
        });
      } catch (err) {
        if (err?.status === 404 || err?.status === 405) {
          throw new ApiError({
            status: err.status,
            code: err.code || 'METHOD_NOT_ALLOWED',
            message: 'Máy chủ hiện chưa hỗ trợ xóa tài khoản (DELETE /api/v1/auth/me). Tài khoản chưa bị xóa.'
          });
        }
        throw err;
      }
    } else {
      await simulateDelay(320);
      try {
        const cur = getCurrentUser();
        const emailKey = String(cur?.email || '').trim().toLowerCase();
        if (emailKey && typeof localStorage !== 'undefined') {
          const map = readMockResetPasswords();
          if (emailKey in map) {
            delete map[emailKey];
            localStorage.setItem(MOCK_RESET_PASSWORDS_KEY, JSON.stringify(map));
          }
        }
      } catch {
        // Ignore storage cleanup error
      }
    }

    // Chỉ xóa phiên & cache dữ liệu người dùng sau khi API thành công (giữ nguyên cấu hình kết nối)
    clearAuthSession();
    return { deleted: true };
  },

  /**
   * Bước 1: Gửi mã xác nhận khôi phục mật khẩu qua Email hoặc SĐT
   */
  async requestPasswordReset({ method = 'email', contact = '' } = {}) {
    const cleanMethod = method === 'phone' ? 'phone' : 'email';
    const rawContact = String(contact || '').trim();

    if (cleanMethod === 'email') {
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(rawContact)) {
        throw new ApiError({
          status: 422,
          code: 'VALIDATION_ERROR',
          message: 'Vui lòng nhập địa chỉ email hợp lệ.'
        });
      }
    } else {
      const normalizedPhone = rawContact.replace(/[\s.-]/g, '');
      if (!/^(?:\+?84|0)\d{8,10}$/.test(normalizedPhone)) {
        throw new ApiError({
          status: 422,
          code: 'VALIDATION_ERROR',
          message: 'Vui lòng nhập số điện thoại hợp lệ (9–11 chữ số).'
        });
      }
    }

    if (isMockApiEnabled()) {
      await simulateDelay(260);
      const otp = '482910';
      const tx = {
        method: cleanMethod,
        contact: rawContact,
        otp,
        verified: false,
        expiresAt: Date.now() + 5 * 60 * 1000
      };
      try {
        if (typeof sessionStorage !== 'undefined') {
          sessionStorage.setItem(MOCK_RESET_TX_KEY, JSON.stringify(tx));
        }
      } catch {
        // Ignore session storage errors
      }
      return {
        sent: true,
        method: cleanMethod,
        contact: rawContact,
        demo_otp: otp,
        expires_in: 45
      };
    }

    try {
      return await apiRequest('/api/v1/auth/forgot-password', {
        method: 'POST',
        body: { method: cleanMethod, contact: rawContact },
        auth: false
      });
    } catch (err) {
      if (err?.status === 404 || err?.status === 405) {
        throw new ApiError({
          status: err.status,
          code: err.code || 'NOT_IMPLEMENTED',
          message: 'Máy chủ hiện chưa hỗ trợ khôi phục mật khẩu (/api/v1/auth/forgot-password).'
        });
      }
      throw err;
    }
  },

  /**
   * Bước 2: Xác thực mã OTP 6 chữ số
   */
  async verifyPasswordResetOtp({ contact = '', otp = '' } = {}) {
    const cleanOtp = String(otp || '').replace(/\D/g, '');
    if (!/^\d{6}$/.test(cleanOtp)) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Vui lòng nhập đủ 6 chữ số mã xác thực OTP.'
      });
    }

    if (isMockApiEnabled()) {
      await simulateDelay(220);
      let tx = null;
      try {
        if (typeof sessionStorage !== 'undefined') {
          tx = JSON.parse(sessionStorage.getItem(MOCK_RESET_TX_KEY) || 'null');
        }
      } catch {
        tx = null;
      }

      if (!tx || Date.now() > Number(tx.expiresAt || 0)) {
        throw new ApiError({
          status: 410,
          code: 'OTP_EXPIRED',
          message: 'Mã xác thực đã hết hạn. Vui lòng gửi lại mã mới.'
        });
      }

      if (tx.otp !== cleanOtp) {
        throw new ApiError({
          status: 422,
          code: 'INVALID_OTP',
          message: 'Mã xác thực chưa đúng. Vui lòng kiểm tra lại.'
        });
      }

      tx.verified = true;
      try {
        if (typeof sessionStorage !== 'undefined') {
          sessionStorage.setItem(MOCK_RESET_TX_KEY, JSON.stringify(tx));
        }
      } catch {
        // Ignore session storage errors
      }
      return { verified: true, contact: tx.contact || contact };
    }

    try {
      return await apiRequest('/api/v1/auth/verify-reset-otp', {
        method: 'POST',
        body: { contact: String(contact || '').trim(), otp: cleanOtp },
        auth: false
      });
    } catch (err) {
      if (err?.status === 404 || err?.status === 405) {
        throw new ApiError({
          status: err.status,
          code: err.code || 'NOT_IMPLEMENTED',
          message: 'Máy chủ hiện chưa hỗ trợ xác thực OTP (/api/v1/auth/verify-reset-otp).'
        });
      }
      throw err;
    }
  },

  /**
   * Bước 3: Cập nhật mật khẩu mới sau khi xác thực OTP
   */
  async confirmPasswordReset({ contact = '', otp = '', reset_token = '', new_password = '', confirm_password } = {}) {
    const cleanPwd = String(new_password || '');
    const cleanOtp = String(otp || '').replace(/\D/g, '');
    const cleanResetToken = String(reset_token || '').trim();

    if (cleanPwd.length < 8 || !/[A-Z]/.test(cleanPwd) || !/[0-9]/.test(cleanPwd)) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Mật khẩu mới cần ít nhất 8 ký tự, gồm chữ hoa và chữ số.'
      });
    }
    if (confirm_password !== undefined && cleanPwd !== String(confirm_password || '')) {
      throw new ApiError({
        status: 422,
        code: 'PASSWORD_CONFIRM_MISMATCH',
        message: 'Mật khẩu xác nhận không khớp. Vui lòng kiểm tra lại.'
      });
    }

    if (isMockApiEnabled()) {
      await simulateDelay(260);
      let tx = null;
      try {
        if (typeof sessionStorage !== 'undefined') {
          tx = JSON.parse(sessionStorage.getItem(MOCK_RESET_TX_KEY) || 'null');
        }
      } catch {
        tx = null;
      }

      if (!tx || !tx.verified || tx.otp !== cleanOtp) {
        throw new ApiError({
          status: 401,
          code: 'UNAUTHORIZED',
          message: 'Phiên xác thực OTP chưa hợp lệ. Vui lòng thực hiện lại.'
        });
      }

      const targetContact = String(tx.contact || contact || '').trim();
      saveMockResetPassword(targetContact, cleanPwd);
      try {
        if (typeof sessionStorage !== 'undefined') {
          sessionStorage.removeItem(MOCK_RESET_TX_KEY);
        }
      } catch {
        // Ignore session storage errors
      }
      return { updated: true, contact: targetContact };
    }

    const body = {
      contact: String(contact || '').trim(),
      reset_token: cleanResetToken,
      new_password: cleanPwd
    };
    if (cleanOtp) {
      body.otp = cleanOtp;
    }
    if (confirm_password !== undefined) {
      body.confirm_password = String(confirm_password || '');
    }

    try {
      return await apiRequest('/api/v1/auth/reset-password', {
        method: 'POST',
        body,
        auth: false
      });
    } catch (err) {
      if (err?.status === 404 || err?.status === 405) {
        throw new ApiError({
          status: err.status,
          code: err.code || 'NOT_IMPLEMENTED',
          message: 'Máy chủ hiện chưa hỗ trợ đặt lại mật khẩu (/api/v1/auth/reset-password).'
        });
      }
      throw err;
    }
  },

  /**
   * Đổi mật khẩu từ Hồ sơ cá nhân
   */
  async changePassword({ current_password = '', new_password = '', confirm_password } = {}) {
    const cleanCurrent = String(current_password || '');
    const cleanNew = String(new_password || '');

    if (!cleanCurrent) {
      throw new ApiError({
        status: 422,
        code: 'CURRENT_PASSWORD_REQUIRED',
        message: 'Vui lòng nhập mật khẩu hiện tại.'
      });
    }
    if (cleanNew.length < 8) {
      throw new ApiError({
        status: 422,
        code: 'NEW_PASSWORD_TOO_SHORT',
        message: 'Mật khẩu mới phải có tối thiểu 8 ký tự.'
      });
    }
    if (cleanNew === cleanCurrent) {
      throw new ApiError({
        status: 422,
        code: 'NEW_PASSWORD_SAME',
        message: 'Mật khẩu mới phải khác mật khẩu hiện tại.'
      });
    }
    if (confirm_password !== undefined && cleanNew !== String(confirm_password || '')) {
      throw new ApiError({
        status: 422,
        code: 'PASSWORD_CONFIRM_MISMATCH',
        message: 'Xác nhận mật khẩu mới chưa khớp.'
      });
    }

    if (isMockApiEnabled()) {
      await simulateDelay(240);
      const user = getCurrentUser();
      const emailKey = String(user?.email || MOCK_USER.email).trim().toLowerCase();
      const mockPwdMap = readMockResetPasswords();
      const savedPwd = mockPwdMap[emailKey];
      const isCurrentInvalid = savedPwd
        ? cleanCurrent !== savedPwd
        : (cleanCurrent === 'wrong' || cleanCurrent === 'wrongpass' || cleanCurrent === '000000');

      if (isCurrentInvalid) {
        throw new ApiError({
          status: 403,
          code: 'INVALID_CURRENT_PASSWORD',
          message: 'Mật khẩu hiện tại không đúng. Vui lòng thử lại.'
        });
      }

      saveMockResetPassword(emailKey, cleanNew);
      return { updated: true };
    }

    if (!getToken()) {
      throw new ApiError({
        status: 401,
        code: 'UNAUTHORIZED',
        message: 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.'
      });
    }

    const body = {
      current_password: cleanCurrent,
      new_password: cleanNew
    };
    if (confirm_password !== undefined) {
      body.confirm_password = String(confirm_password || '');
    }

    try {
      const res = await apiRequest('/api/v1/auth/change-password', {
        method: 'POST',
        body,
        auth: true
      });
      // Backend revokes all old JWT sessions by incrementing token_version and returns a fresh token.
      if (res?.access_token && typeof localStorage !== 'undefined') {
        try {
          localStorage.setItem('tripwise_token', String(res.access_token).trim());
        } catch {
          // Ignore storage errors
        }
      }
      return res;
    } catch (err) {
      if (err?.status === 404 || err?.status === 405) {
        throw new ApiError({
          status: err.status,
          code: err.code || 'NOT_IMPLEMENTED',
          message: 'Máy chủ hiện chưa hỗ trợ đổi mật khẩu (/api/v1/auth/change-password).'
        });
      }
      throw err;
    }
  },

  /**
   * Lấy cấu hình công khai Google Sign-In từ Backend (không chứa secret).
   */
  async getGoogleAuthConfig() {
    if (isMockApiEnabled()) {
      return {
        enabled: false,
        provider: 'disabled',
        authorize_url: null,
        apple_enabled: false,
        requires_setup: true
      };
    }
    return apiRequest('/api/v1/auth/google/config', {
      method: 'GET',
      auth: false,
      dedupe: true
    });
  },

  /**
   * Khởi tạo luồng đăng nhập Google qua Supabase PKCE (S256 + oauth_state CSRF trong redirect_to).
   * Tham số `oauth_state` được gắn vào `redirect_to` theo chuẩn Supabase Auth PKCE để bảo toàn
   * qua redirect vòng về cùng `?code=...`, kết hợp với `code_verifier` dùng một lần có TTL.
   */
  async startGoogleSignIn({ redirectPath } = {}) {
    const cfg = await this.getGoogleAuthConfig();
    if (!cfg?.enabled || !cfg?.authorize_url) {
      throw new ApiError({
        status: 503,
        code: 'GOOGLE_OAUTH_NOT_CONFIGURED',
        message: 'Đăng nhập bằng Google chưa được kích hoạt trên máy chủ (cần cấu hình Google OAuth trên Supabase/Backend).'
      });
    }

    const toBase64Url = (bytes) => {
      let binary = '';
      bytes.forEach((b) => {
        binary += String.fromCharCode(b);
      });
      return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
    };

    const verifierBytes = new Uint8Array(48);
    const stateBytes = new Uint8Array(24);
    window.crypto.getRandomValues(verifierBytes);
    window.crypto.getRandomValues(stateBytes);

    const codeVerifier = toBase64Url(verifierBytes);
    const state = toBase64Url(stateBytes);
    const digest = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(codeVerifier));
    const codeChallenge = toBase64Url(new Uint8Array(digest));

    const createdAtStr = String(Date.now());
    const nativeAndroid = isNativeAndroid();
    let savedToStorage = false;
    try {
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.setItem('tripwise_google_pkce_verifier', codeVerifier);
        sessionStorage.setItem('tripwise_google_oauth_state', state);
        sessionStorage.setItem('tripwise_google_pkce_created_at', createdAtStr);
        savedToStorage = true;
      }
    } catch {
      // Fallback checked below
    }
    if (nativeAndroid) {
      try {
        if (typeof localStorage !== 'undefined') {
          localStorage.setItem('tripwise_google_pkce_verifier', codeVerifier);
          localStorage.setItem('tripwise_google_oauth_state', state);
          localStorage.setItem('tripwise_google_pkce_created_at', createdAtStr);
          savedToStorage = true;
        }
      } catch {
        // Ignore if sessionStorage succeeded
      }
    }
    if (!savedToStorage) {
      throw new ApiError({
        status: 400,
        code: 'STORAGE_UNAVAILABLE',
        message: 'Trình duyệt không cho phép lưu phiên bảo mật tạm (sessionStorage) để đăng nhập Google.'
      });
    }

    let redirectToUrl = '';
    if (nativeAndroid && !redirectPath?.startsWith('tripwise://')) {
      const deepLinkUrl = new URL(OAUTH_DEEP_LINK_CALLBACK_URI);
      deepLinkUrl.searchParams.set('oauth_state', state);
      redirectToUrl = deepLinkUrl.toString();
    } else if (redirectPath && /^tripwise:\/\//i.test(redirectPath)) {
      const deepLinkUrl = new URL(redirectPath);
      deepLinkUrl.searchParams.set('oauth_state', state);
      redirectToUrl = deepLinkUrl.toString();
    } else {
      const targetPath = redirectPath || window.location.pathname;
      const callbackUrl = new URL(targetPath, window.location.origin);
      callbackUrl.searchParams.set('oauth_state', state);
      redirectToUrl = callbackUrl.toString();
    }

    const url = new URL(cfg.authorize_url);
    url.searchParams.set('provider', 'google');
    url.searchParams.set('redirect_to', redirectToUrl);
    url.searchParams.set('code_challenge', codeChallenge);
    url.searchParams.set('code_challenge_method', 's256');
    url.searchParams.set('prompt', 'select_account');

    window.location.assign(url.toString());
    return { redirected: true, redirect_to: redirectToUrl };
  },

  /**
   * Hoàn tất callback Supabase PKCE từ Google (tiêu thụ state & verifier một lần chống replay,
   * kiểm tra TTL, đổi mã PKCE trên Backend, lưu phiên TripWise).
   */
  async completeGoogleCallback(searchParams) {
    const params = searchParams instanceof URLSearchParams ? searchParams : new URLSearchParams(searchParams || '');
    const oauthError = params.get('error') || params.get('error_code');
    const oauthErrorDesc = params.get('error_description') || '';
    const code = (params.get('code') || '').trim();
    const returnedState = (params.get('oauth_state') || params.get('state') || '').trim();

    if (!oauthError && !code) {
      return null;
    }

    let expectedState = '';
    let codeVerifier = '';
    let rawCreatedAt = '';
    try {
      if (typeof sessionStorage !== 'undefined') {
        expectedState = sessionStorage.getItem('tripwise_google_oauth_state') || '';
        codeVerifier = sessionStorage.getItem('tripwise_google_pkce_verifier') || '';
        rawCreatedAt = sessionStorage.getItem('tripwise_google_pkce_created_at') || '';
        sessionStorage.removeItem('tripwise_google_oauth_state');
        sessionStorage.removeItem('tripwise_google_pkce_verifier');
        sessionStorage.removeItem('tripwise_google_pkce_created_at');
      }
    } catch {
      // Ignore sessionStorage cleanup errors
    }
    try {
      if (typeof localStorage !== 'undefined') {
        if (isNativeAndroid() && (!expectedState || !codeVerifier || !rawCreatedAt)) {
          expectedState = expectedState || localStorage.getItem('tripwise_google_oauth_state') || '';
          codeVerifier = codeVerifier || localStorage.getItem('tripwise_google_pkce_verifier') || '';
          rawCreatedAt = rawCreatedAt || localStorage.getItem('tripwise_google_pkce_created_at') || '';
        }
        localStorage.removeItem('tripwise_google_oauth_state');
        localStorage.removeItem('tripwise_google_pkce_verifier');
        localStorage.removeItem('tripwise_google_pkce_created_at');
      }
    } catch {
      // Ignore localStorage cleanup errors
    }

    if (oauthError) {
      const isCancelled = /access_denied|cancel/i.test(oauthError) || /cancel/i.test(oauthErrorDesc);
      throw new ApiError({
        status: 400,
        code: isCancelled ? 'OAUTH_CANCELLED' : 'OAUTH_PROVIDER_ERROR',
        message: isCancelled
          ? 'Bạn đã hủy đăng nhập bằng Google.'
          : 'Đăng nhập bằng Google không thành công. Vui lòng thử lại hoặc dùng Email & Mật khẩu.'
      });
    }

    if (!expectedState || !returnedState || expectedState !== returnedState) {
      throw new ApiError({
        status: 400,
        code: 'OAUTH_STATE_MISMATCH',
        message: 'Phiên xác thực Google không hợp lệ hoặc đã được sử dụng (mã bảo vệ state không khớp). Vui lòng thử lại.'
      });
    }

    // R2.3 fail-closed callback timestamp guard: reject missing, invalid, non-integer, future, or expired timestamps.
    const PKCE_MAX_AGE_MS = 10 * 60 * 1000;
    const nowMs = Date.now();
    const trimmedCreatedAt = String(rawCreatedAt || '').trim();
    const createdAt = /^\d+$/.test(trimmedCreatedAt) ? Number(trimmedCreatedAt) : NaN;
    if (
      !Number.isSafeInteger(createdAt) ||
      createdAt <= 0 ||
      createdAt > nowMs ||
      nowMs - createdAt > PKCE_MAX_AGE_MS
    ) {
      throw new ApiError({
        status: 400,
        code: 'OAUTH_STATE_EXPIRED',
        message: 'Phiên đăng nhập Google không hợp lệ hoặc đã quá hạn. Vui lòng bắt đầu lại.'
      });
    }

    if (!codeVerifier) {
      throw new ApiError({
        status: 400,
        code: 'PKCE_VERIFIER_MISSING',
        message: 'Thiếu mã xác thực PKCE. Vui lòng bắt đầu đăng nhập lại bằng Google.'
      });
    }

    const response = await apiRequest('/api/v1/auth/google', {
      method: 'POST',
      body: { code, code_verifier: codeVerifier },
      auth: false,
      dedupe: false
    });

    if (response?.user) {
      response.user = normalizeUserProfile(response.user, { useMockDefaults: false });
    }
    setAuthSession({ ...response, forceResetCache: true });
    return response;
  },

  /**
   * Đăng xuất & xóa sạch toàn bộ phiên + cache dữ liệu tài khoản cũ (giữ nguyên cấu hình kết nối)
   */
  logout() {
    clearAuthSession();
    try {
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.removeItem('tripwise_google_oauth_state');
        sessionStorage.removeItem('tripwise_google_pkce_verifier');
        sessionStorage.removeItem('tripwise_google_pkce_created_at');
      }
      if (typeof localStorage !== 'undefined') {
        localStorage.removeItem('tripwise_google_oauth_state');
        localStorage.removeItem('tripwise_google_pkce_verifier');
        localStorage.removeItem('tripwise_google_pkce_created_at');
      }
    } catch {
      // Ignore storage errors
    }
    return Promise.resolve({ success: true });
  }
};

export class AuthService {
  static login(email, password) {
    return authService.login(email, password);
  }
  static register(userData) {
    return authService.register(userData);
  }
  static requestPasswordReset(payload) {
    return authService.requestPasswordReset(payload);
  }
  static verifyPasswordResetOtp(payload) {
    return authService.verifyPasswordResetOtp(payload);
  }
  static confirmPasswordReset(payload) {
    return authService.confirmPasswordReset(payload);
  }
  static changePassword(payload) {
    return authService.changePassword(payload);
  }
  static fetchMe() {
    return authService.fetchMe();
  }
  static updateProfile(payload) {
    return authService.updateProfile(payload);
  }
  static deleteAccount(payload) {
    return authService.deleteAccount(payload);
  }
  static logout() {
    return authService.logout();
  }
}
