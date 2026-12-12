/**
 * // Đường dẫn: frontend/src/js/native/platform.js
 * TripWise - Platform Detection Helpers (Web vs Capacitor Android Native)
 */

function getCapacitorGlobal() {
  if (typeof window === 'undefined') return null;
  return window.Capacitor || null;
}

/**
 * Kiểm tra xem ứng dụng có đang chạy trong môi trường native (Capacitor Android/iOS) không.
 * @returns {boolean}
 */
export function isNativePlatform() {
  try {
    const cap = getCapacitorGlobal();
    if (!cap) return false;
    if (typeof cap.isNativePlatform === 'function') {
      return Boolean(cap.isNativePlatform());
    }
    const platform = typeof cap.getPlatform === 'function' ? cap.getPlatform() : 'web';
    return platform === 'android' || platform === 'ios';
  } catch {
    return false;
  }
}

/**
 * Trả về tên nền tảng hiện tại: 'android' | 'ios' | 'web'
 * @returns {'android' | 'ios' | 'web'}
 */
export function getPlatformName() {
  try {
    const cap = getCapacitorGlobal();
    if (cap && typeof cap.getPlatform === 'function') {
      const name = String(cap.getPlatform() || 'web').toLowerCase();
      if (name === 'android' || name === 'ios' || name === 'web') {
        return name;
      }
    }
  } catch {
    // Fallback to web
  }
  return 'web';
}

/**
 * Kiểm tra ứng dụng có đang chạy trên Capacitor Android Native không.
 * @returns {boolean}
 */
export function isNativeAndroid() {
  return isNativePlatform() && getPlatformName() === 'android';
}

/**
 * Kiểm tra ứng dụng có đang chạy trên trình duyệt Web (không phải Capacitor Native) không.
 * @returns {boolean}
 */
export function isWeb() {
  return !isNativePlatform();
}
