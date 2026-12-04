/**
 * // Đường dẫn: frontend/src/js/core/auth-storage.js
 * TripWise - Auth Session & Token Storage Manager
 * Quản lý access_token (tripwise_token) và user profile (tripwise_user) trong localStorage.
 */

import { STORAGE_KEYS } from './config.js';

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

export function setAuthSession({ access_token, token, user } = {}) {
  try {
    if (typeof localStorage === 'undefined') return;
    const finalToken = access_token || token;
    if (finalToken) {
      localStorage.setItem(STORAGE_KEYS.TOKEN, String(finalToken));
    }
    if (user && typeof user === 'object') {
      localStorage.setItem(STORAGE_KEYS.USER, JSON.stringify(user));
    }
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem('isLoggedIn', 'true');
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
    }
  } catch (err) {
    console.warn('[auth-storage] Không thể cập nhật user:', err);
  }
  return merged;
}

export function clearAuthSession() {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.removeItem(STORAGE_KEYS.TOKEN);
      localStorage.removeItem(STORAGE_KEYS.USER);
    }
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem('isLoggedIn');
    }
  } catch (err) {
    console.warn('[auth-storage] Không thể xóa phiên đăng nhập:', err);
  }
}

export function isAuthenticated() {
  return Boolean(getToken());
}
