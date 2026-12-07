/**
 * // Đường dẫn: frontend/src/js/native/share.js
 * TripWise - Cross-Platform Share (Capacitor Share / Web Share / Clipboard Fallback)
 * & External Google Maps Directions Launcher
 */

import { isNativeAndroid } from './platform.js';

function getCapacitorSharePlugin() {
  if (typeof window === 'undefined') return null;
  return window.Capacitor?.Plugins?.Share || null;
}

async function copyTextToClipboard(text) {
  const value = String(text || '');
  if (!value) return false;

  if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      // Fallback below for insecure HTTP contexts
    }
  }

  if (typeof document !== 'undefined') {
    try {
      const textarea = document.createElement('textarea');
      textarea.value = value;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      textarea.style.pointerEvents = 'none';
      document.body.appendChild(textarea);
      textarea.select();
      const copied = document.execCommand('copy');
      document.body.removeChild(textarea);
      return Boolean(copied);
    } catch {
      return false;
    }
  }

  return false;
}

/**
 * Chia sẻ nội dung / link mời nhóm trên cả Android Native lẫn Web.
 * - Ưu tiên Capacitor Share plugin (trên Android Native) hoặc Web Share API (`navigator.share`).
 * - Tự động fallback sang sao chép Clipboard (`navigator.clipboard.writeText(url || text)`).
 * @param {{ title?: string, text?: string, url?: string }} payload
 * @returns {Promise<{ method: 'native' | 'clipboard', success: boolean }>}
 */
export async function shareContent({ title = 'TripWise', text = '', url = '' } = {}) {
  const cleanTitle = String(title || 'TripWise').trim();
  const cleanText = String(text || '').trim();
  const cleanUrl = String(url || '').trim();
  const fallbackCopyValue = cleanUrl || cleanText || cleanTitle;

  // 1. Ưu tiên Capacitor Share plugin khi chạy Android Native
  const capShare = getCapacitorSharePlugin();
  if (isNativeAndroid() && capShare && typeof capShare.share === 'function') {
    try {
      await capShare.share({
        title: cleanTitle,
        text: cleanText,
        url: cleanUrl || undefined,
        dialogTitle: cleanTitle
      });
      return { method: 'native', success: true };
    } catch (err) {
      // Nếu người dùng tự đóng hộp thoại share, không ép fallback ghi đè clipboard trừ khi plugin không hỗ trợ
      if (/cancel|abort/i.test(String(err?.message || ''))) {
        return { method: 'native', success: false };
      }
    }
  }

  // 2. Web Share API (trên Chrome Mobile / Android WebView mới / Safari)
  if (typeof navigator !== 'undefined' && typeof navigator.share === 'function') {
    try {
      const shareData = { title: cleanTitle };
      if (cleanText) shareData.text = cleanText;
      if (cleanUrl) shareData.url = cleanUrl;
      await navigator.share(shareData);
      return { method: 'native', success: true };
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return { method: 'native', success: false };
      }
      // Tiếp tục fallback sang clipboard nếu Web Share bị chặn
    }
  }

  // 3. Fallback tự động sang Clipboard
  const copied = await copyTextToClipboard(fallbackCopyValue);
  return { method: 'clipboard', success: copied };
}

/**
 * Mở chỉ đường Google Maps tới tọa độ hoặc tên địa điểm.
 * Hoạt động mượt trên cả trình duyệt Web và Capacitor Android WebView.
 * @param {number|string} lat
 * @param {number|string} lng
 * @param {string} placeName
 * @returns {string} URL chỉ đường Google Maps đã mở
 */
export function openExternalMapDirections(lat, lng, placeName = '') {
  const hasCoords = Number.isFinite(Number(lat)) && Number.isFinite(Number(lng));
  const destination = hasCoords
    ? `${Number(lat)},${Number(lng)}`
    : String(placeName || 'Đà Lạt').trim();

  const mapsUrl = `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(destination)}`;

  if (typeof window !== 'undefined') {
    const opened = window.open(mapsUrl, '_blank', 'noopener,noreferrer');
    if (!opened && isNativeAndroid()) {
      window.location.href = mapsUrl;
    }
  }

  return mapsUrl;
}
