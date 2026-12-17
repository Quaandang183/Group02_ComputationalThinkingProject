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

function simulateDelay(ms = 320) {
  return new Promise((resolve) => setTimeout(resolve, ms));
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

      if (cleanPassword === 'wrong' || cleanPassword === '000000') {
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

      try {
        const remote = await apiRequest('/api/v1/auth/me', {
          method: 'PUT',
          body: patch,
          auth: true
        });
        const merged = normalizeUserProfile({ ...(remote || {}), ...patch }, { useMockDefaults: false });
        updateStoredUser(merged);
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
    }

    // Chỉ xóa phiên & cache dữ liệu người dùng sau khi API thành công (giữ nguyên cấu hình kết nối)
    clearAuthSession();
    return { deleted: true };
  },

  /**
   * Đăng xuất & xóa sạch toàn bộ phiên + cache dữ liệu tài khoản cũ (giữ nguyên cấu hình kết nối)
   */
  logout() {
    clearAuthSession();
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
