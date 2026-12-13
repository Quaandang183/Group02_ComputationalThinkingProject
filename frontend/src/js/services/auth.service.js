/**
 * // Đường dẫn: frontend/src/js/services/auth.service.js
 * TripWise - Authentication Service (Hỗ trợ cả Mock API & FastAPI thật)
 */

import { apiRequest, ApiError } from '../core/api-client.js';
import { isMockApiEnabled } from '../core/config.js';
import {
  getToken,
  getCurrentUser,
  setAuthSession,
  updateStoredUser,
  clearAuthSession,
  isAuthenticated
} from '../core/auth-storage.js';
import { MOCK_USER, MOCK_AUTH_RESPONSE } from './mock-data.js';
import { groupService } from './group.service.js';

function normalizeUserProfile(rawUser = {}) {
  const userId = rawUser.user_id || rawUser.id || MOCK_USER.user_id;
  return {
    ...MOCK_USER,
    ...rawUser,
    user_id: userId,
    id: userId,
    full_name: rawUser.full_name || rawUser.name || MOCK_USER.full_name,
    email: rawUser.email || MOCK_USER.email,
    avatar_url: rawUser.avatar_url || MOCK_USER.avatar_url,
    preferences: {
      ...(MOCK_USER.preferences || {}),
      ...(rawUser.preferences || {})
    },
    stats: {
      ...(MOCK_USER.stats || {}),
      ...(rawUser.stats || {})
    }
  };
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

      // Cho phép test nhanh case sai mật khẩu ở chế độ Mock
      if (cleanPassword === 'wrong' || cleanPassword === '000000') {
        throw new ApiError({
          status: 401,
          code: 'UNAUTHORIZED',
          message: 'Email hoặc mật khẩu không chính xác. Vui lòng thử lại.'
        });
      }

      const existing = getCurrentUser();
      const isSameEmail = existing && existing.email && existing.email.toLowerCase() === cleanEmail.toLowerCase();
      const derivedName = isSameEmail
        ? existing.full_name
        : (cleanEmail.includes('@') ? MOCK_USER.full_name : cleanEmail);

      const user = {
        ...MOCK_USER,
        ...(isSameEmail ? existing : {}),
        email: cleanEmail.includes('@') ? cleanEmail : MOCK_USER.email,
        full_name: derivedName
      };

      const session = {
        ...MOCK_AUTH_RESPONSE,
        user
      };

      setAuthSession(session);
      groupService.syncOwnerFromUser(user);
      return session;
    }

    const response = await apiRequest('/api/v1/auth/login', {
      method: 'POST',
      body: { email: cleanEmail, password: cleanPassword },
      auth: false
    });

    if (response?.user) {
      response.user = normalizeUserProfile(response.user);
      groupService.syncOwnerFromUser(response.user);
    }
    setAuthSession(response);
    return response;
  },

  /**
   * Đăng ký tài khoản mới (POST /api/v1/auth/register)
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

      const user = {
        ...MOCK_USER,
        user_id: `usr_${Date.now()}`,
        full_name: cleanName,
        email: cleanEmail,
        bio: cleanBio || 'Yêu thiên nhiên và văn hóa',
        created_at: new Date().toISOString()
      };

      const session = {
        ...MOCK_AUTH_RESPONSE,
        access_token: `${MOCK_AUTH_RESPONSE.access_token}_${Date.now()}`,
        user
      };

      setAuthSession(session);
      groupService.syncOwnerFromUser(user);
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
      response.user = normalizeUserProfile({
        ...response.user,
        ...(cleanBio ? { bio: cleanBio } : {})
      });
      groupService.syncOwnerFromUser(response.user);
    }

    setAuthSession(response);
    return response;
  },

  /**
   * Đồng bộ thông tin user hiện tại (GET /api/v1/auth/me)
   */
  async fetchMe() {
    const cachedUser = getCurrentUser();

    if (isMockApiEnabled()) {
      const mergedUser = {
        ...MOCK_USER,
        ...(cachedUser || {})
      };
      if (isAuthenticated()) {
        updateStoredUser(mergedUser);
      }
      return mergedUser;
    }

    if (!getToken()) {
      return cachedUser;
    }

    const user = await apiRequest('/api/v1/auth/me', {
      method: 'GET',
      auth: true
    });

    if (user && typeof user === 'object') {
      const normalized = normalizeUserProfile(user);
      updateStoredUser(normalized);
      return normalized;
    }
    return user;
  },

  /**
   * Cập nhật thông tin hồ sơ & sở thích du lịch (PUT /api/v1/auth/me)
   * Hỗ trợ cả Real API (với fallback cục bộ nếu Backend chưa mở route PUT /me) lẫn Mock Mode.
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
      patch.avatar_url = payload.avatar_url.trim();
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

    if (!isMockApiEnabled() && getToken()) {
      try {
        const remote = await apiRequest('/api/v1/auth/me', {
          method: 'PUT',
          body: patch,
          auth: true
        });
        const merged = normalizeUserProfile({ ...(remote || {}), ...patch });
        updateStoredUser(merged);
        groupService.syncOwnerFromUser(merged);
        return merged;
      } catch (err) {
        // Fallback cục bộ nếu Backend chưa triển khai PUT /api/v1/auth/me (404/405)
        if (err?.status !== 404 && err?.status !== 405) {
          throw err;
        }
      }
    } else {
      await simulateDelay(240);
    }

    const updated = normalizeUserProfile(updateStoredUser(patch));
    updateStoredUser(updated);
    groupService.syncOwnerFromUser(updated);
    return updated;
  },

  /**
   * Xóa tài khoản & toàn bộ dữ liệu chuyến đi cục bộ (DELETE /api/v1/auth/me)
   */
  async deleteAccount(payload = {}) {
    if (!isMockApiEnabled() && getToken()) {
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
        if (err?.status !== 404 && err?.status !== 405) {
          throw err;
        }
      }
    } else {
      await simulateDelay(320);
    }

    clearAuthSession();
    try {
      if (typeof localStorage !== 'undefined') {
        const keysToRemove = [];
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k && k.startsWith('tripwise_')) {
            keysToRemove.push(k);
          }
        }
        keysToRemove.forEach((k) => localStorage.removeItem(k));
      }
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.clear();
      }
    } catch {
      // Ignore storage errors
    }

    return { deleted: true };
  },

  /**
   * Đăng xuất & xóa sạch session local
   */
  logout() {
    clearAuthSession();
    return Promise.resolve({ success: true });
  }
};

// Giữ class alias tương thích ngược với code cũ nếu có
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
