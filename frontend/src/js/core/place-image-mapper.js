/**
 * // Đường dẫn: frontend/src/js/core/place-image-mapper.js
 * TripWise - Helper chuẩn hóa & đồng bộ đường dẫn ảnh địa điểm (MOCK + REAL_API)
 * Đảm bảo tên file lowercase ASCII khớp chính xác 100% trên disk, tránh lỗi 404 trên Android / Docker.
 */

import { sanitizeImageUrl } from './auth-storage.js';

const DEST_DIR_PREFIX = '../../images/destinations/';

const EXACT_DESTINATION_FILES = new Set([
  'banh-uot-long-ga.jpg',
  'bao_tang_lam_dong.png',
  'camping.png',
  'cho_da_lat.jpg',
  'chua_linh_phuoc.jpg',
  'dest_dalat.png',
  'dest_hagiang.png',
  'dest_hoian.png',
  'dest_ninhbinh.png',
  'dest_phuquoc.png',
  'dest_sapa.png',
  'dinh_iii_bao_dai.png',
  'doi_da_phu.jpg',
  'ga_dalat.png',
  'hoa_da_quy.jpg',
  'ho_xuan_huong.png',
  'lau_ga_la_e.png',
  'nui_non_song_nuoc.png',
  'place_bao_tang.png',
  'place_cafe.png',
  'place_camp.png',
  'place_ga_dalat.png',
  'place_waterfall.png',
  'thac_datanla.jpg'
]);

const LEGACY_FILENAME_MAP = {
  'dest_temple.png': 'dinh_iii_bao_dai.png',
  'dest_mountains.png': 'nui_non_song_nuoc.png',
  'doi_da_phu.jpg': 'doi_da_phu.jpg',
  'thac_datanla.jpg': 'thac_datanla.jpg',
  'thacdatanla.jpg': 'thac_datanla.jpg',
  'place_bao_tang.png': 'bao_tang_lam_dong.png',
  'place_ga_dalat.png': 'ga_dalat.png'
};

const GENERIC_PLACEHOLDERS = new Set([
  'dest_dalat.png',
  'dest_temple.png',
  'dest_mountains.png',
  'place_cafe.png',
  'place_bao_tang.png',
  'place_ga_dalat.png'
]);

const PLACE_KEYWORD_IMAGE_MAP = [
  { keywords: ['dinh iii', 'dinh 3', 'bao dai'], file: 'dinh_iii_bao_dai.png' },
  { keywords: ['lau ga', 'la e', 'tao ngo'], file: 'lau_ga_la_e.png' },
  { keywords: ['tui mo to'], file: 'place_camp.png' },
  { keywords: ['banh can'], file: 'place_waterfall.png' },
  { keywords: ['banh uot', 'long ga'], file: 'banh-uot-long-ga.jpg' },
  { keywords: ['chua linh phuoc', 'chua ve chai'], file: 'chua_linh_phuoc.jpg' },
  { keywords: ['cho da lat'], file: 'cho_da_lat.jpg' },
  { keywords: ['datanla', 'thac datanla'], file: 'thac_datanla.jpg' },
  { keywords: ['da phu', 'doi da phu'], file: 'doi_da_phu.jpg' },
  { keywords: ['cam trai', 'camping'], file: 'camping.png' },
  { keywords: ['da quy', 'hoa da quy'], file: 'hoa_da_quy.jpg' },
  { keywords: ['ho xuan huong', 'lam vien'], file: 'ho_xuan_huong.png' },
  { keywords: ['ga da lat', 'trai mat'], file: 'ga_dalat.png' },
  { keywords: ['bao tang lam dong', 'nam phuong'], file: 'bao_tang_lam_dong.png' }
];

export function normalizePlaceKey(text) {
  return String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

export function resolveDestinationCoverUrl(destination = '') {
  const q = normalizePlaceKey(destination);
  if (q.includes('hoi an') || q.includes('quang nam')) return `${DEST_DIR_PREFIX}dest_hoian.png`;
  if (q.includes('ninh binh') || q.includes('trang an')) return `${DEST_DIR_PREFIX}dest_ninhbinh.png`;
  if (q.includes('phu quoc') || q.includes('kien giang')) return `${DEST_DIR_PREFIX}dest_phuquoc.png`;
  if (q.includes('sa pa') || q.includes('sapa') || q.includes('lao cai')) return `${DEST_DIR_PREFIX}dest_sapa.png`;
  if (q.includes('ha giang') || q.includes('lung cu')) return `${DEST_DIR_PREFIX}dest_hagiang.png`;
  return `${DEST_DIR_PREFIX}dest_dalat.png`;
}

export function matchPlacePhotoFilename(placeNameOrTitle = '') {
  const q = normalizePlaceKey(placeNameOrTitle);
  if (!q) return '';
  for (const entry of PLACE_KEYWORD_IMAGE_MAP) {
    if (entry.keywords.some((kw) => q.includes(kw))) {
      return entry.file;
    }
  }
  return '';
}

function extractFilenameNormalized(rawPath) {
  const clean = String(rawPath || '').split('?')[0].split('#')[0].trim();
  if (!clean) return '';
  const seg = clean.replace(/\\/g, '/').split('/').pop() || '';
  try {
    return decodeURIComponent(seg);
  } catch {
    return seg;
  }
}

export function resolvePlaceImageUrl(rawUrl, placeNameOrTitle = '', fallbackDestination = '') {
  const raw = String(rawUrl || '').trim();
  const destFallback = resolveDestinationCoverUrl(fallbackDestination || placeNameOrTitle);

  if (/^(https?:\/\/|data:image\/|blob:)/i.test(raw)) {
    return sanitizeImageUrl(raw, destFallback);
  }

  // Chuẩn hóa đường dẫn từ export.assets/images/... -> ./images/... (tương thích Vite base: './')
  const normalizedExportRaw = raw.replace(/^(\.\/|\/)?export\.assets\/images\//i, '../../images/');
  const fileFromUrl = extractFilenameNormalized(normalizedExportRaw);
  const lowerAsciiFile = normalizePlaceKey(fileFromUrl).replace(/\s+/g, '_');

  let matchedExactLocalFile = '';
  if (fileFromUrl && EXACT_DESTINATION_FILES.has(fileFromUrl)) {
    matchedExactLocalFile = fileFromUrl;
  } else if (lowerAsciiFile && EXACT_DESTINATION_FILES.has(lowerAsciiFile)) {
    matchedExactLocalFile = lowerAsciiFile;
  } else if (lowerAsciiFile && LEGACY_FILENAME_MAP[lowerAsciiFile]) {
    matchedExactLocalFile = LEGACY_FILENAME_MAP[lowerAsciiFile];
  } else if (fileFromUrl) {
    const ciHit = Array.from(EXACT_DESTINATION_FILES).find((f) => f.toLowerCase() === fileFromUrl.toLowerCase());
    if (ciHit) matchedExactLocalFile = ciHit;
  }

  const titleMatchedFile = matchPlacePhotoFilename(placeNameOrTitle);

  // Nếu BE/cache trả thiếu, trả ảnh không tồn tại hoặc trả placeholder cũ -> nâng cấp theo tên địa điểm nếu có ảnh thật tương ứng
  if (!matchedExactLocalFile || (titleMatchedFile && GENERIC_PLACEHOLDERS.has(matchedExactLocalFile))) {
    if (titleMatchedFile && EXACT_DESTINATION_FILES.has(titleMatchedFile)) {
      return `${DEST_DIR_PREFIX}${titleMatchedFile}`;
    }
  }

  if (matchedExactLocalFile) {
    return `${DEST_DIR_PREFIX}${matchedExactLocalFile}`;
  }

  return sanitizeImageUrl(destFallback, destFallback);
}

/**
 * Map đường dẫn export.assets/images/... -> ./images/... tương thích Vite base: './'
 */
export function mapExportAssetImagePath(rawPath = '') {
  const raw = String(rawPath || '').trim();
  if (!raw) return '';
  if (/^(\.\/|\/)?export\.assets\/images\//i.test(raw)) {
    return raw.replace(/^(\.\/|\/)?export\.assets\/images\//i, './images/');
  }
  return raw;
}
