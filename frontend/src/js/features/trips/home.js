/**
 * // Đường dẫn: frontend/src/js/features/trips/home.js
 * TripWise - Home Screen Active Trip Sync (Loading / Empty / Error + Retry), Search/Filter & Destination Routing
 */

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth, escapeHtml, sanitizeImageUrl } from '../../core/auth-storage.js';
import { authService } from '../../services/auth.service.js';
import { tripsService } from '../../services/trips.service.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const DEFAULT_AVATAR_URL = '../../images/avatars/avatar.png';

function parseIsoDate(isoStr) {
  if (!isoStr) return null;
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function formatRangeShort(startStr, endStr) {
  const s = parseIsoDate(startStr);
  const e = parseIsoDate(endStr);
  if (!s || !e) return '';
  const sd = String(s.getDate()).padStart(2, '0');
  const sm = String(s.getMonth() + 1).padStart(2, '0');
  const ed = String(e.getDate()).padStart(2, '0');
  const em = String(e.getMonth() + 1).padStart(2, '0');
  if (s.getMonth() === e.getMonth() && s.getFullYear() === e.getFullYear()) {
    return `${sd} - ${ed}/${em}/${e.getFullYear()}`;
  }
  return `${sd}/${sm} - ${ed}/${em}/${e.getFullYear()}`;
}

function normalizeQuery(text) {
  return String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

function renderUpcomingTripCardInto(slotEl, activeTrip) {
  clearLoadingState(slotEl);
  const tid = encodeURIComponent(activeTrip.trip_id || '');
  const itineraryUrl = `./itinerary.html${tid ? `?trip_id=${tid}` : ''}`;

  const startDate = parseIsoDate(activeTrip.start_date);
  const dayNum = startDate ? String(startDate.getDate()).padStart(2, '0') : '--';
  const monthLbl = startDate ? `TH${startDate.getMonth() + 1}` : 'CHUYẾN';
  const statusLabel = 'Chuyến đi sắp tới';
  const rangeStr = formatRangeShort(activeTrip.start_date, activeTrip.end_date);
  const baseTitle = activeTrip.title || activeTrip.destination || 'Chuyến đi của bạn';
  const fullTitle = rangeStr ? `${baseTitle} • ${rangeStr}` : baseTitle;
  const temp = activeTrip.days?.[0]?.weather_forecast?.temp_max_c;
  const tempText = temp !== undefined && temp !== null ? `${temp}°` : '22°';
  const daysCount = Array.isArray(activeTrip.days) && activeTrip.days.length > 0
    ? activeTrip.days.length
    : Math.max(1, Number(activeTrip.days_count) || 1);
  const nights = Math.max(0, daysCount - 1);

  slotEl.innerHTML = `
    <a href="${escapeHtml(itineraryUrl)}" class="upcoming-trip-card" data-trip-id="${escapeHtml(activeTrip.trip_id || '')}" title="Xem chi tiết chuyến đi sắp tới">
      <div class="upcoming-date-box">
        <span class="upcoming-day-num">${escapeHtml(dayNum)}</span>
        <span class="upcoming-month-lbl">${escapeHtml(monthLbl)}</span>
      </div>
      <div class="upcoming-details">
        <span class="upcoming-label">${escapeHtml(statusLabel)}</span>
        <h3 class="upcoming-title">${escapeHtml(fullTitle)}</h3>
      </div>
      <div class="upcoming-stats-col">
        <div class="upcoming-weather-pill">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#556653" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"></path>
          </svg>
          <span>${escapeHtml(tempText)}</span>
        </div>
        <span class="upcoming-duration-badge">${escapeHtml(`${daysCount} ngày ${nights} đêm`)}</span>
      </div>
    </a>
  `;

  document.querySelectorAll('a[href="itinerary.html"], a[href^="itinerary.html?"]').forEach((link) => {
    if (!link.classList.contains('btn-dest-explore-round')) {
      link.href = itineraryUrl;
    }
  });
  const navMapLink = document.getElementById('navMapLink');
  if (navMapLink && tid) {
    navMapLink.href = `./map.html?trip_id=${tid}`;
  }
}

function initHomeTrips() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;

  // 1. Tạo slot động thay thế thẻ upcoming-trip-card tĩnh (tránh nhấp nháy chuyến đi demo)
  const staticUpcomingCard = document.querySelector('.upcoming-trip-card');
  let upcomingSlot = document.getElementById('homeUpcomingTripSlot');
  if (!upcomingSlot && staticUpcomingCard) {
    upcomingSlot = document.createElement('section');
    upcomingSlot.id = 'homeUpcomingTripSlot';
    upcomingSlot.setAttribute('aria-label', 'Trạng thái chuyến đi sắp tới');
    staticUpcomingCard.replaceWith(upcomingSlot);
  }

  function renderUpcomingEmpty() {
    if (!upcomingSlot) return;
    clearLoadingState(upcomingSlot);
    renderEmptyState(upcomingSlot, {
      title: 'Chưa có chuyến đi sắp tới',
      description: 'Hãy để TripWise AI thiết kế lịch trình cá nhân hóa cho hành trình tiếp theo của bạn.',
      icon: 'compass',
      actionLabel: 'Tạo chuyến đi mới',
      onAction: () => {
        window.location.href = './plan.html';
      },
      compact: true
    });
  }

  async function loadHomeTripState() {
    if (!upcomingSlot) return;

    if (isMockApiEnabled()) {
      const { trip: activeTrip } = await tripsService.getActiveTripOrById();
      if (activeTrip && activeTrip.trip_id) {
        renderUpcomingTripCardInto(upcomingSlot, activeTrip);
      } else {
        renderUpcomingEmpty();
      }
      return;
    }

    // Real API Mode: Loading -> gọi GET /api/v1/auth/me + GET /api/v1/trips -> Empty / Loaded / Error + Retry
    renderLoadingState(upcomingSlot, {
      message: 'Đang tải thông tin chuyến đi của bạn...',
      variant: 'skeleton',
      count: 1
    });

    try {
      const [me, tripsRes] = await Promise.all([
        authService.fetchMe(),
        tripsService.listTrips()
      ]);

      if (me) {
        const displayName = me.full_name || me.name || 'Người dùng TripWise';
        const avatarUrl = sanitizeImageUrl(me.avatar_url, DEFAULT_AVATAR_URL);
        document.querySelectorAll('.traveler-name').forEach((el) => {
          el.textContent = displayName;
        });
        document.querySelectorAll('.avatar-ring img').forEach((img) => {
          img.src = avatarUrl;
          img.alt = displayName;
        });
      }

      const items = Array.isArray(tripsRes?.items) ? tripsRes.items : [];
      if (items.length === 0) {
        tripsService.clearActiveTrip();
        renderUpcomingEmpty();
        return;
      }

      const cachedActive = tripsService.getActiveTrip();
      const matchedSummary =
        (cachedActive && items.find((t) => t.trip_id === cachedActive.trip_id)) ||
        items.find((t) => String(t.status || '').toUpperCase() === 'ACTIVE') ||
        items[0];

      const displayTrip =
        cachedActive && cachedActive.trip_id === matchedSummary.trip_id
          ? cachedActive
          : matchedSummary;

      renderUpcomingTripCardInto(upcomingSlot, displayTrip);
    } catch (err) {
      clearLoadingState(upcomingSlot);
      renderErrorState(upcomingSlot, {
        title: 'Không thể tải dữ liệu Trang chủ',
        message: err?.message || 'Không thể kết nối tới máy chủ TripWise. Vui lòng thử lại.',
        onRetry: loadHomeTripState,
        compact: true
      });
    }
  }

  loadHomeTripState();

  // 2. Gắn điều hướng các thẻ điểm đến gợi ý -> ./suggestion.html?destination=... (Khám phá độc lập, không yêu cầu active trip)
  const destTrack = document.querySelector('.destinations-scroll-track');
  const destCards = Array.from(document.querySelectorAll('.destination-article-card'));

  destCards.forEach((card) => {
    const destTitle = card.querySelector('.dest-card-h3')?.textContent?.trim();
    if (!destTitle) return;
    const exploreUrl = `./suggestion.html?destination=${encodeURIComponent(destTitle)}&return_to=home`;

    const exploreBtn = card.querySelector('.btn-dest-explore-round');
    if (exploreBtn) {
      exploreBtn.href = exploreUrl;
      exploreBtn.setAttribute('title', `Khám phá địa điểm tại ${destTitle}`);
    }

    card.style.cursor = 'pointer';
    card.addEventListener('click', (e) => {
      if (e.target.closest('a, button')) return;
      window.location.href = exploreUrl;
    });
  });

  // 3. Kích hoạt thanh tìm kiếm & nút bộ lọc trên Trang chủ
  const searchInput = document.querySelector('.search-pill-input input');
  const filterBtn = document.querySelector('.btn-search-filter');
  let searchEmptySlot = null;

  const filterHomeDestinations = (rawQuery) => {
    const q = normalizeQuery(rawQuery);
    let visibleCount = 0;

    destCards.forEach((card) => {
      const text = normalizeQuery(card.textContent);
      const matched = !q || text.includes(q);
      card.style.display = matched ? '' : 'none';
      if (matched) visibleCount += 1;
    });

    if (destTrack) {
      if (visibleCount === 0 && q) {
        if (!searchEmptySlot) {
          searchEmptySlot = document.createElement('div');
          searchEmptySlot.id = 'homeSearchEmptyState';
          searchEmptySlot.style.width = '100%';
          destTrack.parentNode?.insertBefore(searchEmptySlot, destTrack.nextSibling);
        }
        destTrack.style.display = 'none';
        searchEmptySlot.style.display = 'block';
        renderEmptyState(searchEmptySlot, {
          title: `Không tìm thấy "${rawQuery.trim()}"`,
          description: 'Bạn có thể để TripWise AI lập kế hoạch trực tiếp cho điểm đến này.',
          icon: 'search',
          actionLabel: `Lập kế hoạch tới ${rawQuery.trim()}`,
          onAction: () => {
            window.location.href = `./plan.html?destination=${encodeURIComponent(rawQuery.trim())}`;
          },
          secondaryLabel: 'Xóa tìm kiếm',
          onSecondaryAction: () => {
            if (searchInput) {
              searchInput.value = '';
              filterHomeDestinations('');
              searchInput.focus();
            }
          },
          compact: true
        });
      } else {
        destTrack.style.display = '';
        if (searchEmptySlot) searchEmptySlot.style.display = 'none';
      }
    }
  };

  if (searchInput) {
    searchInput.addEventListener('input', () => {
      filterHomeDestinations(searchInput.value);
    });
    searchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        const val = searchInput.value.trim();
        if (val) {
          window.location.href = `./plan.html?destination=${encodeURIComponent(val)}`;
        } else {
          showToast('Nhập tên tỉnh/thành phố bạn muốn khám phá nhé!', 'info', 2200);
        }
      }
    });
  }

  if (filterBtn) {
    filterBtn.addEventListener('click', () => {
      const q = searchInput?.value?.trim() || '';
      const qs = q ? `?query=${encodeURIComponent(q)}&return_to=home` : '?return_to=home';
      window.location.href = `./suggestion.html${qs}`;
    });
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initHomeTrips);
} else {
  initHomeTrips();
}
