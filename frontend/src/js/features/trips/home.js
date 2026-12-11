/**
 * // Đường dẫn: frontend/src/js/features/trips/home.js
 * TripWise - Home Screen Active Trip Sync & Suggested Destination Routing (src/screens/trip/home.html)
 */

import { tripsService } from '../../services/trips.service.js';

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

function initHomeTrips() {
  // 1. Đồng bộ thẻ Chuyến đi sắp tới / Đang áp dụng (ACTIVE)
  const activeTrip = tripsService.getActiveTrip();
  const upcomingCard = document.querySelector('.upcoming-trip-card');

  if (activeTrip && upcomingCard) {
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
  }

  // 2. Gắn điều hướng các thẻ điểm đến gợi ý -> ./plan.html?destination=...
  document.querySelectorAll('.destination-article-card').forEach((card) => {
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
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initHomeTrips);
} else {
  initHomeTrips();
}
