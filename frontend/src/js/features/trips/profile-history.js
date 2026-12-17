/**
 * // Đường dẫn: frontend/src/js/features/trips/profile-history.js
 * TripWise - Trip History Modal Sync Controller (src/screens/account/profile.html)
 * Đồng bộ danh sách "Lịch sử chuyến đi" trực tiếp với tripsService (active trip + history)
 * để tên chuyến đi khớp 100% với itinerary.html và budget.html.
 */

import { isMockApiEnabled } from '../../core/config.js';
import { tripsService } from '../../services/trips.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../../services/mock-data.js';
import {
  renderEmptyState,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

function parseIso(isoStr) {
  const m = String(isoStr || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return null;
  return { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) };
}

function formatDateVN(isoStr) {
  const p = parseIso(isoStr);
  if (!p) return isoStr || '';
  return `${String(p.d).padStart(2, '0')}/${String(p.m).padStart(2, '0')}/${p.y}`;
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function buildSyncedHistoryList() {
  const active = tripsService.getActiveTrip() || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);
  const rawHistory = tripsService.getTripsHistory();
  const seen = new Set();
  const combined = [];

  const pushNormalized = (item) => {
    if (!item) return;
    const id = item.trip_id || item.title;
    if (seen.has(id)) return;
    seen.add(id);

    const start = parseIso(item.start_date) || { y: 2026, m: 12, d: 12 };
    const dateRange =
      item.start_date && item.end_date
        ? `${formatDateVN(item.start_date)} – ${formatDateVN(item.end_date)}`
        : item.date || '';

    const stopsCount =
      Number(item.places_count) > 0
        ? Number(item.places_count)
        : Array.isArray(item.days)
          ? item.days.reduce((sum, day) => sum + (day.items?.length || 0), 0)
          : Math.max(4, (Number(item.days_count) || 3) * 2);

    combined.push({
      trip_id: item.trip_id || '',
      status: item.status || 'ACTIVE',
      title: item.title || 'Chuyến đi TripWise',
      location: item.destination || 'Việt Nam',
      date: dateRange,
      month: start.m,
      year: start.y,
      places: `${stopsCount} địa điểm`,
      timestamp: start.y * 10000 + start.m * 100 + start.d
    });
  };

  pushNormalized(active);
  for (const h of rawHistory) {
    pushNormalized(h);
  }

  return combined;
}

function initProfileTripHistory() {
  initGlobalNetworkAndKeyboardGuard();
  const historyList = document.getElementById('historyTripsList');
  if (!historyList) return;

  const filterMonth = document.getElementById('historyFilterMonth');
  const filterYear = document.getElementById('historyFilterYear');
  const btnSortNewest = document.getElementById('btnSortNewest');
  const btnSortOldest = document.getElementById('btnSortOldest');
  const btnOpenHistory = document.getElementById('btnOpenHistory');
  const btnStatTrips = document.getElementById('btnStatTrips');

  let currentSortOrder = 'newest';

  function renderHistory() {
    const trips = buildSyncedHistoryList();
    const selMonth = filterMonth ? filterMonth.value : 'all';
    const selYear = filterYear ? filterYear.value : 'all';

    const filtered = trips
      .filter((trip) => {
        if (selMonth !== 'all' && trip.month !== parseInt(selMonth, 10)) return false;
        if (selYear !== 'all' && trip.year !== parseInt(selYear, 10)) return false;
        return true;
      })
      .sort((a, b) => (currentSortOrder === 'newest' ? b.timestamp - a.timestamp : a.timestamp - b.timestamp));

    historyList.innerHTML = '';

    if (filtered.length === 0) {
      renderEmptyState(historyList, {
        title: 'Không có chuyến đi nào',
        description: 'Không tìm thấy chuyến đi phù hợp với tháng/năm đang lọc.',
        icon: 'compass',
        actionLabel: 'Xem tất cả chuyến đi',
        onAction: () => {
          if (filterMonth) filterMonth.value = 'all';
          if (filterYear) filterYear.value = 'all';
          renderHistory();
        },
        compact: true
      });
      return;
    }

    filtered.forEach((trip) => {
      const card = document.createElement('div');
      card.className = 'history-trip-card';
      card.dataset.tripId = trip.trip_id;
      card.innerHTML = `
        <div class="history-trip-main">
          <div class="history-trip-title">${escapeHtml(trip.title)}</div>
          <div class="history-trip-location">${escapeHtml(trip.location)}</div>
          <div class="history-trip-date-row">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#1F3D2E" stroke-width="2"><rect width="18" height="18" x="3" y="4" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
            <span>${escapeHtml(trip.date)}</span>
          </div>
        </div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span class="history-trip-count-badge">${escapeHtml(trip.places)}</span>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#75816F" stroke-width="2"><path d="m9 18 6-6-6-6"/></svg>
        </div>
      `;
      card.addEventListener('click', () => {
        const qs = trip.trip_id ? `?trip_id=${encodeURIComponent(trip.trip_id)}` : '';
        window.location.href = `../trip/itinerary.html${qs}`;
      });
      historyList.appendChild(card);
    });
  }

  // Expose globally so existing profile modal open triggers re-render cleanly
  window.renderHistoryTrips = renderHistory;

  filterMonth?.addEventListener('change', renderHistory);
  filterYear?.addEventListener('change', renderHistory);

  btnSortNewest?.addEventListener('click', () => {
    currentSortOrder = 'newest';
    btnSortNewest.classList.add('active');
    btnSortOldest?.classList.remove('active');
    renderHistory();
  });

  btnSortOldest?.addEventListener('click', () => {
    currentSortOrder = 'oldest';
    btnSortOldest.classList.add('active');
    btnSortNewest?.classList.remove('active');
    renderHistory();
  });

  btnOpenHistory?.addEventListener('click', renderHistory);
  btnStatTrips?.addEventListener('click', renderHistory);

  renderHistory();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initProfileTripHistory);
  } else {
    initProfileTripHistory();
  }
}
