/**
 * // Đường dẫn: frontend/src/js/native/geolocation.js
 * TripWise - Cross-Platform Geolocation, Haversine Distance & QA Mock GPS Override
 * Hỗ trợ mượt cả Capacitor Android Native (Plugins.Geolocation) lẫn Web Browser API.
 */

import { isNativeAndroid } from './platform.js';

const MOCK_GPS_STORAGE_KEY = 'tripwise_mock_gps_location';
const EARTH_RADIUS_METERS = 6371000;

function toRadians(degrees) {
  return (Number(degrees) * Math.PI) / 180;
}

/**
 * Tính khoảng cách chính xác (đơn vị: mét) giữa 2 tọa độ GPS bằng công thức Haversine.
 * @param {number} lat1
 * @param {number} lon1
 * @param {number} lat2
 * @param {number} lon2
 * @returns {number} Khoảng cách tính bằng mét (làm tròn 1 chữ số thập phân)
 */
export function calculateHaversineMeters(lat1, lon1, lat2, lon2) {
  const phi1 = toRadians(lat1);
  const phi2 = toRadians(lat2);
  const deltaPhi = toRadians(Number(lat2) - Number(lat1));
  const deltaLambda = toRadians(Number(lon2) - Number(lon1));

  const sinHalfLat = Math.sin(deltaPhi / 2);
  const sinHalfLon = Math.sin(deltaLambda / 2);

  const a =
    sinHalfLat * sinHalfLat +
    Math.cos(phi1) * Math.cos(phi2) * sinHalfLon * sinHalfLon;
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));

  return Math.round(EARTH_RADIUS_METERS * c * 10) / 10;
}

/**
 * Thiết lập tọa độ GPS giả lập trong sessionStorage để QA kiểm thử Check-in (<= 300m và > 300m) trên máy tính.
 * @param {{ latitude: number, longitude: number, accuracy_meters?: number }} coords
 */
export function setMockLocation({ latitude, longitude, accuracy_meters = 15 } = {}) {
  if (typeof sessionStorage === 'undefined') return;
  const lat = Number(latitude);
  const lng = Number(longitude);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) {
    throw new Error('Tọa độ giả lập không hợp lệ (latitude/longitude phải là số).');
  }
  const payload = {
    latitude: lat,
    longitude: lng,
    accuracy_meters: Number.isFinite(Number(accuracy_meters)) ? Number(accuracy_meters) : 15,
    is_mock: true,
    timestamp: Date.now()
  };
  sessionStorage.setItem(MOCK_GPS_STORAGE_KEY, JSON.stringify(payload));
}

/**
 * Đọc tọa độ GPS giả lập hiện tại (nếu có).
 * @returns {{ latitude: number, longitude: number, accuracy_meters: number, is_mock: true, timestamp: number } | null}
 */
export function getMockLocation() {
  if (typeof sessionStorage === 'undefined') return null;
  try {
    const raw = sessionStorage.getItem(MOCK_GPS_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (Number.isFinite(Number(parsed?.latitude)) && Number.isFinite(Number(parsed?.longitude))) {
      return {
        latitude: Number(parsed.latitude),
        longitude: Number(parsed.longitude),
        accuracy_meters: Number(parsed.accuracy_meters) || 15,
        is_mock: true,
        timestamp: parsed.timestamp || Date.now()
      };
    }
  } catch {
    // Ignore invalid JSON
  }
  return null;
}

/**
 * Xóa tọa độ GPS giả lập để quay về lấy GPS thật từ thiết bị.
 */
export function clearMockLocation() {
  if (typeof sessionStorage === 'undefined') return;
  try {
    sessionStorage.removeItem(MOCK_GPS_STORAGE_KEY);
  } catch {
    // Ignore storage errors
  }
}

function getCapacitorGeolocationPlugin() {
  if (typeof window === 'undefined') return null;
  return window.Capacitor?.Plugins?.Geolocation || null;
}

function isPermissionDeniedError(err) {
  if (!err) return false;
  if (err.code === 'GPS_PERMISSION_DENIED' || err.code === 1) return true;
  return /denied|permission/i.test(String(err.message || ''));
}

function isApproximateFallbackEligible(err) {
  if (!err || isPermissionDeniedError(err)) return false;
  const code = err?.code;
  if (code === 2 || code === 3 || code === 'GPS_UNAVAILABLE' || code === 'GPS_TIMEOUT') {
    return true;
  }
  return /timeout|unavailable|location disabled/i.test(String(err?.message || ''));
}

function normalizePositionPayload(pos) {
  const accuracy = Math.round(Number(pos?.coords?.accuracy) || 0);
  return {
    latitude: Number(pos.coords.latitude),
    longitude: Number(pos.coords.longitude),
    accuracy_meters: accuracy,
    is_approximate: accuracy > 100,
    is_mock: false,
    timestamp: pos.timestamp || Date.now()
  };
}

function isPermissionStateDenied(permState) {
  if (!permState || typeof permState !== 'object') return false;
  const fine = String(permState.location || '').toLowerCase();
  const coarse = String(permState.coarseLocation || '').toLowerCase();
  if (fine === 'granted' || coarse === 'granted') {
    return false;
  }
  return fine === 'denied' && (!coarse || coarse === 'denied');
}

function mapGeolocationError(err) {
  if (err?.code === 'GPS_PERMISSION_DENIED' || err?.code === 'GPS_UNAVAILABLE' || err?.code === 'GPS_TIMEOUT') {
    return err;
  }
  const code = err?.code;
  if (code === 1 || /denied|permission/i.test(String(err?.message || ''))) {
    const mapped = new Error('Ứng dụng chưa được cấp quyền truy cập vị trí GPS. Vui lòng bật quyền vị trí trong cài đặt.');
    mapped.code = 'GPS_PERMISSION_DENIED';
    return mapped;
  }
  if (code === 2) {
    const mapped = new Error('Không thể xác định tín hiệu GPS lúc này. Vui lòng kiểm tra kết nối định vị của thiết bị.');
    mapped.code = 'GPS_UNAVAILABLE';
    return mapped;
  }
  if (code === 3 || /timeout/i.test(String(err?.message || ''))) {
    const mapped = new Error('Quá thời gian lấy tọa độ GPS. Vui lòng thử lại ở khu vực thoáng hơn.');
    mapped.code = 'GPS_TIMEOUT';
    return mapped;
  }
  const mapped = new Error(err?.message || 'Không thể lấy vị trí hiện tại. Vui lòng thử lại.');
  mapped.code = 'GPS_UNKNOWN';
  return mapped;
}

function requestBrowserGeolocationOnce(geoOpts) {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(
      (pos) => resolve(normalizePositionPayload(pos)),
      (err) => reject(err),
      geoOpts
    );
  });
}

/**
 * Lấy tọa độ hiện tại của thiết bị:
 * 1. Nếu có tọa độ giả lập (setMockLocation) trong sessionStorage -> trả về ngay để phục vụ QA/Demo.
 * 2. Nếu đang chạy trên Capacitor Android và có plugin Geolocation -> xin quyền runtime (chấp nhận cả
 *    vị trí chính xác lẫn vị trí gần đúng coarseLocation trên Android 12+), tự thử lại ở chế độ độ chính xác
 *    thường nếu chỉ được cấp vị trí gần đúng.
 * 3. Fallback sang Web Geolocation API (trên Android WebView được Capacitor BridgeWebChromeClient xin quyền
 *    ACCESS_COARSE_LOCATION / ACCESS_FINE_LOCATION tự động), kèm cơ chế fallback vị trí gần đúng.
 * @param {{ enableHighAccuracy?: boolean, timeout?: number, maximumAge?: number, ignoreMock?: boolean }} options
 * @returns {Promise<{ latitude: number, longitude: number, accuracy_meters: number, is_approximate?: boolean, is_mock: boolean, timestamp: number }>}
 */
export async function getCurrentPosition(options = {}) {
  const {
    enableHighAccuracy = true,
    timeout = 10000,
    maximumAge = 0,
    ignoreMock = false
  } = options;

  if (!ignoreMock) {
    const mockCoords = getMockLocation();
    if (mockCoords) {
      return mockCoords;
    }
  }

  const coarseFallbackOpts = {
    enableHighAccuracy: false,
    timeout: Math.max(3000, Math.min(timeout, 6000)),
    maximumAge: Math.max(maximumAge, 30000)
  };

  // 1. Ưu tiên Capacitor Geolocation plugin khi chạy Android Native
  const capGeo = getCapacitorGeolocationPlugin();
  if (isNativeAndroid() && capGeo && typeof capGeo.getCurrentPosition === 'function') {
    try {
      let permState = null;
      if (typeof capGeo.checkPermissions === 'function') {
        permState = await capGeo.checkPermissions().catch(() => null);
      }
      const hasAnyGrant =
        permState &&
        (permState.location === 'granted' || permState.coarseLocation === 'granted');
      if (!hasAnyGrant && typeof capGeo.requestPermissions === 'function') {
        permState = await capGeo.requestPermissions();
      }
      if (isPermissionStateDenied(permState)) {
        throw mapGeolocationError({ code: 1, message: 'Location permission denied' });
      }

      const onlyCoarseGranted =
        permState &&
        permState.coarseLocation === 'granted' &&
        permState.location !== 'granted';

      try {
        const pos = await capGeo.getCurrentPosition({
          enableHighAccuracy: onlyCoarseGranted ? false : enableHighAccuracy,
          timeout,
          maximumAge
        });
        return normalizePositionPayload(pos);
      } catch (primaryErr) {
        if (enableHighAccuracy && !onlyCoarseGranted && isApproximateFallbackEligible(primaryErr)) {
          const coarsePos = await capGeo.getCurrentPosition(coarseFallbackOpts);
          return normalizePositionPayload(coarsePos);
        }
        throw primaryErr;
      }
    } catch (err) {
      // Nếu người dùng đã từ chối quyền vị trí -> báo ngay, không gọi lại navigator.geolocation gây hỏi lặp
      if (isPermissionDeniedError(err)) {
        throw mapGeolocationError(err);
      }
      if (typeof navigator === 'undefined' || !navigator.geolocation) {
        throw mapGeolocationError(err);
      }
    }
  }

  // 2. Web Geolocation API / Capacitor BridgeWebChromeClient
  if (typeof navigator === 'undefined' || !navigator.geolocation) {
    throw new Error('Trình duyệt hoặc thiết bị hiện tại không hỗ trợ định vị GPS.');
  }

  try {
    return await requestBrowserGeolocationOnce({ enableHighAccuracy, timeout, maximumAge });
  } catch (err) {
    if (enableHighAccuracy && isApproximateFallbackEligible(err)) {
      try {
        return await requestBrowserGeolocationOnce(coarseFallbackOpts);
      } catch (fallbackErr) {
        throw mapGeolocationError(fallbackErr);
      }
    }
    throw mapGeolocationError(err);
  }
}
