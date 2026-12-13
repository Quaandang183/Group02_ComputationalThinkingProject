/**
 * // Đường dẫn: frontend/src/js/features/trips/home.js
 * TripWise - Home Screen Active Trip Sync, Empty State, Search/Filter & Destination Routing
 */

import { tripsService } from '../../services/trips.service.js';
import {
  renderEmptyState,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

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

function initHomeTrips() {
  initGlobalNetworkAndKeyboardGuard();

  // 1. Đồng bộ thẻ Chuyến đi sắp tới / Đang áp dụng (ACTIVE) hoặc hiển thị Empty State khi chưa có chuyến đi
  const activeTrip = tripsService.getActiveTrip();
  const upcomingCard = document.querySelector('.upcoming-trip-card');

  if (activeTrip && activeTrip.trip_id && upcomingCard) {
    const tid = encodeURIComponent(activeTrip.trip_id || '');
    const itineraryUrl = `./itinerary.html${tid ? `?trip_id=${tid}` : ''}`;
    upcomingCard.href = itineraryUrl;
    upcomingCard.setAttribute('data-trip-id', activeTrip.trip_id || '');

    const startDate = parseIsoDate(activeTrip.start_date);
    const dayNumEl = upcomingCard.querySelector('.upcoming-day-num');
    const monthLblEl = upcomingCard.querySelector('.upcoming-month-lbl');
    const labelEl = upcomingCard.querySelector('.upcoming-label');
    const titleEl = upcomingCard.querySelector('.upcoming-title');
    const weatherEl = upcomingCard.querySelector('.upcoming-weather-pill span');
    const durationEl = upcomingCard.querySelector('.upcoming-duration-badge');

    if (startDate && dayNumEl) {
      dayNumEl.textContent = String(startDate.getDate()).padStart(2, '0');
    }
    if (startDate && monthLblEl) {
      monthLblEl.textContent = `TH${startDate.getMonth() + 1}`;
    }
    if (labelEl) {
      labelEl.textContent = activeTrip.status === 'ACTIVE'
        ? 'Chuyến đi đang áp dụng (ACTIVE)'
        : 'Chuyến đi sắp tới';
    }
    if (titleEl) {
      const rangeStr = formatRangeShort(activeTrip.start_date, activeTrip.end_date);
      const baseTitle = activeTrip.title || activeTrip.destination || 'Chuyến đi của bạn';
      titleEl.textContent = rangeStr ? `${baseTitle} • ${rangeStr}` : baseTitle;
    }
    if (weatherEl) {
      const temp = activeTrip.days?.[0]?.weather_forecast?.temp_max_c;
      if (temp !== undefined && temp !== null) {
        weatherEl.textContent = `${temp}°`;
      }
    }
    if (durationEl) {
      const daysCount = activeTrip.days?.length || 1;
      const nights = Math.max(0, daysCount - 1);
      durationEl.textContent = `${daysCount} ngày ${nights} đêm`;
    }

    // Đồng bộ link Lịch trình trên BottomBar và quick action kèm trip_id
    document.querySelectorAll('a[href="itinerary.html"]').forEach((link) => {
      if (!link.classList.contains('btn-dest-explore-round')) {
        link.href = itineraryUrl;
      }
    });
  } else if (upcomingCard && !activeTrip) {
    // Hiển thị Empty State gọn đẹp kèm nút điều hướng tạo chuyến đi mới
    const emptySlot = document.createElement('section');
    emptySlot.id = 'homeUpcomingEmptyState';
    emptySlot.setAttribute('aria-label', 'Chưa có chuyến đi sắp tới');
    upcomingCard.replaceWith(emptySlot);

    renderEmptyState(emptySlot, {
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

  // 2. Gắn điều hướng các thẻ điểm đến gợi ý -> ./plan.html?destination=...
  const destTrack = document.querySelector('.destinations-scroll-track');
  const destCards = Array.from(document.querySelectorAll('.destination-article-card'));

  destCards.forEach((card) => {
    const destTitle = card.querySelector('.dest-card-h3')?.textContent?.trim();
    if (!destTitle) return;
    const planUrl = `./plan.html?destination=${encodeURIComponent(destTitle)}`;

    const exploreBtn = card.querySelector('.btn-dest-explore-round');
    if (exploreBtn) {
      exploreBtn.href = planUrl;
      exploreBtn.setAttribute('title', `Lập kế hoạch tới ${destTitle}`);
    }

    card.style.cursor = 'pointer';
    card.addEventListener('click', (e) => {
      if (e.target.closest('a, button')) return;
      window.location.href = planUrl;
    });
  });

  // 3. Kích hoạt thanh tìm kiếm & nút bộ lọc trên Trang chủ (loại bỏ nút chết)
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
      const qs = q ? `?query=${encodeURIComponent(q)}` : '';
      window.location.href = `./suggestion.html${qs}`;
    });
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initHomeTrips);
} else {
  initHomeTrips();
}
