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

function getCapacitorFilesystemPlugin() {
  if (typeof window === 'undefined') return null;
  return window.Capacitor?.Plugins?.Filesystem || null;
}

function sanitizeDownloadFilename(filename, defaultFilename = 'TripWise_File', requiredExt = '.pdf') {
  const raw = String(filename || defaultFilename).trim();
  const cleaned = raw.replace(/[<>:"/\\|?*\x00-\x1F]+/g, '_').replace(/_+/g, '_').replace(/^_+|_+$/g, '');
  const base = cleaned || defaultFilename;
  const lowerExt = String(requiredExt || '').toLowerCase();
  if (!lowerExt) return base;
  return base.toLowerCase().endsWith(lowerExt) ? base : `${base}${lowerExt}`;
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = String(reader.result || '');
      const idx = result.indexOf(',');
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(new Error('Không thể đọc dữ liệu tệp PDF.'));
    reader.readAsDataURL(blob);
  });
}

function triggerWebBlobDownload(blob, filename) {
  if (typeof document === 'undefined' || typeof URL === 'undefined') {
    return false;
  }
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.rel = 'noopener noreferrer';
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => {
    try {
      URL.revokeObjectURL(objectUrl);
    } catch {
      // Ignore cleanup error
    }
  }, 60000);
  return true;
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

async function shareOrDownloadFileBlob(blob, filename, options = {}) {
  const mimeType = String(options.mimeType || blob?.type || 'application/octet-stream');
  const ext = String(options.extension || '').trim();
  const defaultFilename = String(options.defaultFilename || `TripWise_File${ext}`).trim();
  if (!(blob instanceof Blob) || blob.size === 0) {
    throw new Error('Dữ liệu tệp xuất ra không hợp lệ hoặc bị rỗng.');
  }

  const safeFilename = sanitizeDownloadFilename(filename, defaultFilename, ext);
  const shareTitle = String(options.title || 'Lịch trình chuyến đi TripWise').trim();
  const shareText = String(options.text || `Chia sẻ tệp TripWise: ${safeFilename}`).trim();
  const nativeAndroid = isNativeAndroid();

  if (nativeAndroid) {
    const capFs = getCapacitorFilesystemPlugin();
    const capShare = getCapacitorSharePlugin();

    if (capFs && typeof capFs.writeFile === 'function') {
      try {
        const base64Data = await blobToBase64(blob);
        const directory = capShare && typeof capShare.share === 'function' ? 'CACHE' : 'DOCUMENTS';
        const writeRes = await capFs.writeFile({
          path: safeFilename,
          data: base64Data,
          directory
        });

        let fileUri = writeRes?.uri || '';
        if (!fileUri && typeof capFs.getUri === 'function') {
          const uriRes = await capFs.getUri({ path: safeFilename, directory });
          fileUri = uriRes?.uri || '';
        }

        if (capShare && typeof capShare.share === 'function' && fileUri) {
          try {
            await capShare.share({
              title: shareTitle,
              text: shareText,
              url: fileUri,
              files: [fileUri],
              dialogTitle: shareTitle
            });
            return {
              method: 'capacitor-share',
              success: true,
              filename: safeFilename,
              size: blob.size,
              uri: fileUri
            };
          } catch (shareErr) {
            if (/cancel|abort/i.test(String(shareErr?.message || ''))) {
              return {
                method: 'capacitor-share',
                success: false,
                filename: safeFilename,
                size: blob.size,
                uri: fileUri
              };
            }
          }
        }

        return {
          method: 'capacitor-filesystem',
          success: true,
          filename: safeFilename,
          size: blob.size,
          uri: fileUri
        };
      } catch (fsErr) {
        console.warn('[share.js] Capacitor Filesystem fallback:', fsErr?.message || fsErr);
      }
    }

    if (typeof navigator !== 'undefined' && typeof navigator.share === 'function' && typeof File !== 'undefined') {
      try {
        const sharedFile = new File([blob], safeFilename, { type: mimeType });
        if (!navigator.canShare || navigator.canShare({ files: [sharedFile] })) {
          await navigator.share({
            title: shareTitle,
            text: shareText,
            files: [sharedFile]
          });
          return {
            method: 'web-share-file',
            success: true,
            filename: safeFilename,
            size: blob.size
          };
        }
      } catch (webShareErr) {
        if (webShareErr?.name === 'AbortError') {
          return {
            method: 'web-share-file',
            success: false,
            filename: safeFilename,
            size: blob.size
          };
        }
      }
    }
  }

  const downloaded = triggerWebBlobDownload(blob, safeFilename);
  return {
    method: downloaded ? 'download' : 'blob',
    success: downloaded,
    filename: safeFilename,
    size: blob.size
  };
}

/**
 * Tải xuống hoặc chia sẻ tệp PDF lịch trình mượt mà trên cả Web và Capacitor Android.
 * @param {Blob} blob
 * @param {string} filename
 * @param {{ title?: string, text?: string }} [options]
 */
export async function shareOrDownloadPdf(blob, filename = 'TripWise_Lich_Trinh.pdf', options = {}) {
  return shareOrDownloadFileBlob(blob, filename, {
    ...options,
    mimeType: 'application/pdf',
    extension: '.pdf',
    defaultFilename: 'TripWise_Lich_Trinh.pdf',
    text: options.text || `Chia sẻ lịch trình PDF: ${filename}`
  });
}

/**
 * Tải xuống hoặc mở tệp lịch chuẩn Google Calendar (.ics) trên cả Web và Capacitor Android.
 * @param {string|Blob} icsContentOrBlob
 * @param {string} filename
 * @param {{ title?: string, text?: string }} [options]
 */
export async function shareOrDownloadCalendarFile(icsContentOrBlob, filename = 'TripWise_Lich_Trinh.ics', options = {}) {
  const blob =
    icsContentOrBlob instanceof Blob
      ? icsContentOrBlob
      : new Blob([String(icsContentOrBlob || '')], { type: 'text/calendar;charset=utf-8' });
  return shareOrDownloadFileBlob(blob, filename, {
    ...options,
    mimeType: 'text/calendar',
    extension: '.ics',
    defaultFilename: 'TripWise_Lich_Trinh.ics',
    title: options.title || 'Đồng bộ Google Calendar - TripWise',
    text: options.text || `Nhập tệp lịch trình vào Google Calendar: ${filename}`
  });
}
