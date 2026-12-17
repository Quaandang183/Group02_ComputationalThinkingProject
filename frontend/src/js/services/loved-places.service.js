/**
 * // Đường dẫn: frontend/src/js/services/loved-places.service.js
 * TripWise - Single Source of Truth cho Địa điểm yêu thích (Đồng bộ giữa profile.html và #modalLovedPlaces trên mọi trang)
 */

import { isMockApiEnabled } from '../core/config.js';
import { escapeHtml, sanitizeImageUrl } from '../core/auth-storage.js';
import destDalatImg from '../../images/destinations/dest_dalat.png';
import lauGaImg from '../../images/destinations/lau_ga_la_e.png';
import tuiMoToImg from '../../images/destinations/place_camp.png';
import dinhBaoDaiImg from '../../images/destinations/dinh_iii_bao_dai.png';
import banhCanImg from '../../images/destinations/place_waterfall.png';
import destHoianImg from '../../images/destinations/dest_hoian.png';
import nuiNonImg from '../../images/destinations/nui_non_song_nuoc.png';
import doiDaPhuImg from '../../images/destinations/doi_da_phu.jpg';
import thacDatanlaImg from '../../images/destinations/thac_datanla.jpg';
import banhUotImg from '../../images/destinations/banh-uot-long-ga.jpg';
import choDalatImg from '../../images/destinations/cho_da_lat.jpg';
import chuaLinhPhuocImg from '../../images/destinations/chua_linh_phuoc.jpg';
import baoTangImg from '../../images/destinations/bao_tang_lam_dong.png';
import gaDalatImg from '../../images/destinations/ga_dalat.png';
import hoXuanHuongImg from '../../images/destinations/ho_xuan_huong.png';

export const LOVED_PLACES_STORAGE_KEY = 'tripwise_loved_places_v1';

const DEFAULT_IMAGE_MAP = {
  'dest_dalat.png': destDalatImg,
  'lau_ga_la_e.png': lauGaImg,
  'place_camp.png': tuiMoToImg,
  'dinh_iii_bao_dai.png': dinhBaoDaiImg,
  'place_waterfall.png': banhCanImg,
  'dest_hoian.png': destHoianImg,
  'dest_temple.png': dinhBaoDaiImg,
  'dest_mountains.png': nuiNonImg,
  'nui_non_song_nuoc.png': nuiNonImg,
  'place_cafe.png': lauGaImg,
  'doi_da_phu.jpg': doiDaPhuImg,
  'thac_datanla.jpg': thacDatanlaImg,
  'banh-uot-long-ga.jpg': banhUotImg,
  'cho_da_lat.jpg': choDalatImg,
  'chua_linh_phuoc.jpg': chuaLinhPhuocImg,
  'bao_tang_lam_dong.png': baoTangImg,
  'ga_dalat.png': gaDalatImg,
  'ho_xuan_huong.png': hoXuanHuongImg
};

export const DEFAULT_LOVED_PLACES = [
  {
    id: 'love_tao_ngo',
    title: 'Lẩu gà lá é Tao Ngộ',
    subtitle: 'Ăn uống • ~150.000đ/người',
    category: 'food',
    image: lauGaImg,
    alert: ''
  },
  {
    id: 'love_tui_mo_to',
    title: 'Tiệm Cà Phê Túi Mơ To',
    subtitle: 'Cà phê • Chờ bàn ~25p',
    category: 'food',
    image: tuiMoToImg,
    alert: 'Sóng yếu (tiền mặt)'
  },
  {
    id: 'love_dinh_iii',
    title: 'Dinh III Bảo Đại',
    subtitle: 'Tham quan • 40.000đ',
    category: 'nature',
    image: dinhBaoDaiImg,
    alert: ''
  },
  {
    id: 'love_banh_can_le',
    title: 'Bánh Căn Lệ',
    subtitle: 'Ăn uống • ~40.000đ/người',
    category: 'food',
    image: banhCanImg,
    alert: ''
  }
];

function resolvePlaceImage(rawUrl) {
  const str = String(rawUrl || '').trim();
  for (const [filename, bundledUrl] of Object.entries(DEFAULT_IMAGE_MAP)) {
    if (str.includes(filename)) return bundledUrl;
  }
  return sanitizeImageUrl(str, destDalatImg);
}

function normalizePlace(item, idx = 0) {
  if (!item || typeof item !== 'object') return null;
  const title = String(item.title || item.place_name || '').trim();
  if (!title) return null;
  return {
    id: String(item.id || item.place_id || `love_${idx}_${title.toLowerCase().replace(/[^a-z0-9]/g, '_')}`),
    title,
    subtitle: String(item.subtitle || item.desc || '').trim(),
    category: String(item.category || 'food').trim(),
    image: resolvePlaceImage(item.image || item.image_url),
    alert: String(item.alert || '').trim()
  };
}

export function normalizeVietnameseText(text) {
  return String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

function isNewEmptyMockAccount() {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem('tripwise_trips_empty') === 'true';
  } catch {
    return false;
  }
}

export const lovedPlacesService = {
  getAll() {
    try {
      const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(LOVED_PLACES_STORAGE_KEY) : null;
      if (raw !== null) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          return parsed.map((item, idx) => normalizePlace(item, idx)).filter(Boolean);
        }
      }
    } catch {
      // Fallback to defaults if storage JSON is malformed
    }

    if (isNewEmptyMockAccount() || !isMockApiEnabled()) {
      // Still mirror default saved places if storage hasn't been explicitly cleared unless new empty mock account
      if (isNewEmptyMockAccount()) return [];
    }
    return DEFAULT_LOVED_PLACES.map((item) => ({ ...item }));
  },

  saveAll(list) {
    const clean = (Array.isArray(list) ? list : []).map((item, idx) => normalizePlace(item, idx)).filter(Boolean);
    try {
      if (typeof localStorage !== 'undefined') {
        localStorage.setItem(LOVED_PLACES_STORAGE_KEY, JSON.stringify(clean));
      }
    } catch {
      // Ignore storage quota errors
    }
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('tripwise:loved-updated', { detail: { places: clean } }));
    }
    return clean;
  },

  remove(idOrTitle) {
    const target = String(idOrTitle || '').trim();
    if (!target) return this.getAll();
    const current = this.getAll();
    const next = current.filter((p) => p.id !== target && p.title !== target);
    return this.saveAll(next);
  },

  filterAndSearch(places, { category = 'all', query = '' } = {}) {
    const list = Array.isArray(places) ? places : [];
    const normQuery = normalizeVietnameseText(query);
    return list.filter((place) => {
      if (category && category !== 'all' && place.category !== category) {
        return false;
      }
      if (normQuery) {
        const haystack = normalizeVietnameseText(`${place.title} ${place.subtitle} ${place.alert}`);
        if (!haystack.includes(normQuery)) return false;
      }
      return true;
    });
  },

  buildCardsHtml(places) {
    const list = Array.isArray(places) ? places : [];
    return list
      .map(
        (place) => `
          <div class="loved-card-item" data-category="${escapeHtml(place.category)}" data-loved-id="${escapeHtml(place.id)}">
            <div class="loved-photo-wrap">
              <img src="${escapeHtml(place.image)}" alt="${escapeHtml(place.title)}" onerror="this.src='${escapeHtml(destDalatImg)}'">
              <button type="button" class="btn-loved-heart-badge" data-loved-id="${escapeHtml(place.id)}" title="Bỏ yêu thích" aria-label="Bỏ yêu thích ${escapeHtml(place.title)}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="#E63946" aria-hidden="true">
                  <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>
                </svg>
              </button>
            </div>
            <div class="loved-card-body">
              <div class="loved-card-title">${escapeHtml(place.title)}</div>
              <div class="loved-card-sub">${escapeHtml(place.subtitle)}</div>
              ${
                place.alert
                  ? `<div class="loved-alert-tag">
                      <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true">
                        <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/>
                        <line x1="12" y1="9" x2="12" y2="13"/>
                        <line x1="12" y1="17" x2="12.01" y2="17"/>
                      </svg>
                      <span>${escapeHtml(place.alert)}</span>
                    </div>`
                  : ''
              }
            </div>
          </div>
        `
      )
      .join('');
  }
};
