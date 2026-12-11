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
      return session;
    }

    const response = await apiRequest('/api/v1/auth/login', {
      method: 'POST',
      body: { email: cleanEmail, password: cleanPassword },
      auth: false
    });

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

    if (cleanBio && response?.user) {
      response.user.bio = cleanBio;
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
      updateStoredUser(user);
    }
    return user;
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
  static logout() {
    return authService.logout();
  }
}
