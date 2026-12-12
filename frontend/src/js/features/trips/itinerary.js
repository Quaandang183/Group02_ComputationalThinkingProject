/**
 * // Đường dẫn: frontend/src/js/features/trips/itinerary.js
 * TripWise - Official Active Itinerary Screen Controller (src/screens/trip/itinerary.html)
 * Render động toàn bộ lịch trình ACTIVE (ngày, timeline, ghi chú văn hóa, checklist bền vững)
 * và truyền trip_id xuyên suốt các liên kết điều hướng (map, edit_plan, budget, suggestion).
 */

import { tripsService } from '../../services/trips.service.js';
import '../auth/session-sync.js';

const FALLBACK_IMAGE = '../../images/destinations/dest_dalat.png';

const WEEKDAYS_VN = [
  'Chủ Nhật',
  'Thứ Hai',
  'Thứ Ba',
  'Thứ Tư',
  'Thứ Năm',
  'Thứ Sáu',
  'Thứ Bảy'
];

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatVnd(amount) {
  const num = Math.round(Number(amount) || 0);
  return `${num.toLocaleString('vi-VN')} đ`;
}

function parseIsoDate(isoStr) {
  if (!isoStr) return null;
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function formatDateVN(isoStr) {
  const d = parseIsoDate(isoStr);
  if (!d) return isoStr || '';
  const dd = String(d.getDate()).padStart(2, '0');
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  return `${dd}/${mm}/${d.getFullYear()}`;
}

function initItineraryPage() {
  const tripNameEl = document.querySelector('.trip-name-txt');
  const tripMetaBarEl = document.getElementById('itineraryMetaSummary');
  const shareSubtitleEl = document.querySelector('.share-subtitle');
  const monthTextEl = document.querySelector('.current-month-txt');
  const weekDatesTrack = document.getElementById('itineraryWeekDatesTrack') || document.querySelector('.week-dates-track');
  const dayHeadingEl = document.querySelector('.day-heading-txt');
  const weatherSpanEl = document.querySelector('.weather-badge-box span');
  const timelineContainer = document.getElementById('itineraryTimelineContainer') || document.querySelector('.timeline-track-container');

  const aiBox = document.getElementById('aiReplanningBox');
  const aiDescEl = document.getElementById('aiReplanningDesc');
  const btnAiSuggestion = document.getElementById('btnAiPillGreen');
  const btnManualEdit = document.getElementById('btnManualEditItinerary');
  const btnHeaderEdit = document.getElementById('btnEditItinerary');
  const tabBudgetLink = document.getElementById('tabBudgetLink');
  const tabItineraryLink = document.getElementById('tabItineraryLink');
  const navMapLink = document.getElementById('navMapLink');

  const checklistSection = document.getElementById('itineraryChecklistSection');
  const checklistCountEl = document.getElementById('itineraryChecklistCount');
  const checklistListEl = document.getElementById('itineraryChecklistList');

  const btnPrevDay = document.getElementById('btnItineraryPrevDay');
  const btnNextDay = document.getElementById('btnItineraryNextDay');

  let activeTrip = null;
  let activeDayIndex = 0;

  function wireNavigationLinks(trip) {
    const tid = encodeURIComponent(trip.trip_id || '');
    const suffix = tid ? `?trip_id=${tid}` : '';

    if (tabItineraryLink) tabItineraryLink.href = `itinerary.html${suffix}`;
    if (tabBudgetLink) tabBudgetLink.href = `../finance/budget.html${suffix}`;
    if (navMapLink) navMapLink.href = `map.html${suffix}`;
    if (btnAiSuggestion) btnAiSuggestion.href = `suggestion.html${suffix}`;

    if (btnHeaderEdit) {
      btnHeaderEdit.onclick = () => {
        window.location.href = `edit_plan.html${suffix ? `${suffix}&tab=manual` : '?tab=manual'}`;
      };
    }
    if (btnManualEdit) {
      btnManualEdit.onclick = () => {
        window.location.href = `edit_plan.html${suffix ? `${suffix}&tab=manual` : '?tab=manual'}`;
      };
    }
  }

  function renderTripHeader(trip) {
    if (tripNameEl) {
      tripNameEl.textContent = trip.title || 'Lịch trình chuyến đi';
    }
    if (shareSubtitleEl) {
      shareSubtitleEl.textContent = trip.title || trip.destination || 'TripWise';
    }
    if (tripMetaBarEl) {
      const statusBadge = `<span class="itin-status-badge">${escapeHtml(trip.status || 'ACTIVE')}</span>`;
      const dateSpan = trip.start_date && trip.end_date
        ? `${formatDateVN(trip.start_date)} – ${formatDateVN(trip.end_date)}`
        : `${trip.days?.length || 1} ngày`;
      const totalBudget = trip.budget_summary?.total_budget || trip.budget_summary?.total_estimated || 0;
      const peopleText = `${trip.num_people || 2} người`;
      tripMetaBarEl.innerHTML = `
        <div class="itin-meta-row">
          ${statusBadge}
          <span class="itin-meta-dest">${escapeHtml(trip.destination || '')}</span>
          <span class="itin-meta-sep">•</span>
          <span>${escapeHtml(peopleText)}</span>
        </div>
        <div class="itin-meta-subrow">
          <span>${escapeHtml(dateSpan)}</span>
          ${totalBudget > 0 ? `<span>Ngân sách: <strong>${escapeHtml(formatVnd(totalBudget))}</strong></span>` : ''}
        </div>
      `;
    }
  }

  function renderDayTrack(trip) {
    if (!weekDatesTrack) return;
    const days = Array.isArray(trip.days) ? trip.days : [];
    if (days.length === 0) return;

    if (activeDayIndex >= days.length) activeDayIndex = 0;

    weekDatesTrack.innerHTML = days.map((dayObj, idx) => {
      const d = parseIsoDate(dayObj.date);
      const dayNum = d ? d.getDate() : dayObj.day_number;
      const dow = d ? WEEKDAYS_VN[d.getDay()] : `Ngày ${dayObj.day_number}`;
      const isActive = idx === activeDayIndex;
      return `
        <button type="button" class="date-pill-item ${isActive ? 'active' : ''}" data-day-index="${idx}" data-day-number="${dayObj.day_number}" aria-pressed="${isActive ? 'true' : 'false'}">
          <span class="num">${escapeHtml(dayNum)}</span>
          <span class="dow">${escapeHtml(dow)}</span>
          <span class="indicator-dot"></span>
        </button>
      `;
    }).join('');

    weekDatesTrack.querySelectorAll('.date-pill-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeDayIndex = parseInt(btn.dataset.dayIndex, 10) || 0;
        renderDayTrack(activeTrip);
        renderActiveDayTimeline(activeTrip, activeDayIndex);
      });
    });
  }

  function renderActiveDayTimeline(trip, dayIdx) {
    const days = Array.isArray(trip.days) ? trip.days : [];
    const dayObj = days[dayIdx] || days[0];
    if (!dayObj) return;

    const d = parseIsoDate(dayObj.date);
    if (monthTextEl) {
      monthTextEl.textContent = d
        ? `Tháng ${d.getMonth() + 1}, ${d.getFullYear()}`
        : `Ngày ${dayObj.day_number}`;
    }

    if (dayHeadingEl) {
      dayHeadingEl.textContent = d
        ? `${WEEKDAYS_VN[d.getDay()]} - ${d.getDate()} Tháng ${d.getMonth() + 1}, ${d.getFullYear()}`
        : `Ngày ${dayObj.day_number} • ${dayObj.theme || ''}`;
    }

    if (weatherSpanEl) {
      const wf = dayObj.weather_forecast;
      const tempText = wf && typeof wf === 'object' ? `${wf.temp_max_c ?? 24}°` : String(wf || '24°');
      weatherSpanEl.textContent = tempText;
      if (wf?.condition) {
        weatherSpanEl.parentElement?.setAttribute('title', wf.condition);
      }
    }

    const warningsByItem = new Map();
    (trip.feasibility_warnings || []).forEach((w) => {
      if (w.item_id) warningsByItem.set(w.item_id, w);
    });

    if (timelineContainer) {
      const items = Array.isArray(dayObj.items) ? dayObj.items : [];
      const tid = encodeURIComponent(trip.trip_id || '');

      let html = '<div class="timeline-axis-line" aria-hidden="true"></div>';

      items.forEach((item, idx) => {
        const isFirst = idx === 0;
        const costText = item.estimated_cost > 0 ? formatVnd(item.estimated_cost) : 'Miễn phí';
        const imgSrc = item.image_url || FALLBACK_IMAGE;
        const warning = warningsByItem.get(item.item_id);
        const mapHref = `map.html?trip_id=${tid}&place_id=${encodeURIComponent(item.place_id || item.item_id || '')}`;

        html += `
          <div class="timeline-stop-row" data-item-id="${escapeHtml(item.item_id)}">
            <div class="timeline-marker-col">
              ${isFirst
                ? '<div class="stop-marker-active"><div class="stop-marker-active-inner"></div></div>'
                : '<div class="stop-marker-circle"></div>'}
            </div>
            <article class="timeline-card-main ${isFirst ? 'card-active' : ''}">
              <div class="timeline-card-time-row ${isFirst ? 'time-active' : ''}">
                <span>${escapeHtml(item.start_time)} - ${escapeHtml(item.end_time)}</span>
                ${item.travel_time_minutes ? `<span class="itin-travel-pill">${item.travel_time_minutes}p di chuyển</span>` : ''}
              </div>
              <div class="timeline-card-dest-row">
                <div class="itin-card-title-wrap">
                  <h2 class="${isFirst ? 'timeline-card-title-lg' : 'timeline-card-title-md'}">${escapeHtml(item.place_name)}</h2>
                  ${item.address ? `<div class="itin-card-address">${escapeHtml(item.address)}</div>` : ''}
                </div>
                <img src="${escapeHtml(imgSrc)}" alt="${escapeHtml(item.place_name)}" class="timeline-card-photo" onerror="this.src='${FALLBACK_IMAGE}'">
              </div>
              ${item.cultural_note ? `<p class="itin-cultural-note">${escapeHtml(item.cultural_note)}</p>` : ''}
              ${warning ? `<div class="timeline-card-alert-txt">${escapeHtml(warning.title)} · ${escapeHtml(warning.message)}</div>` : ''}
              <div class="timeline-card-bottom-info">
                <div class="timeline-info-chip">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#1B3B2B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"></path>
                    <path d="M13 5v2"></path><path d="M13 17v2"></path><path d="M13 11v2"></path>
                  </svg>
                  <span>${escapeHtml(costText)}</span>
                </div>
                <a href="${mapHref}" class="timeline-directions-link">
                  <span>Chỉ đường</span>
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M7 17L17 7M17 7H7M17 7V17"/></svg>
                </a>
              </div>
            </article>
          </div>
        `;
      });

      timelineContainer.innerHTML = html;
      document.dispatchEvent(
        new CustomEvent('tripwise:itinerary-rendered', {
          detail: { trip, dayIndex: dayIdx, dayObj }
        })
      );
    }

    // Đồng bộ AI Suggestion Box theo cảnh báo thực tế
    if (aiBox && aiDescEl) {
      const firstWarn = (trip.feasibility_warnings || [])[0];
      if (firstWarn) {
        aiDescEl.textContent = `${firstWarn.message} ${firstWarn.suggestion || ''}`.trim();
      } else {
        aiDescEl.textContent = `Lịch trình ${trip.destination} đã được tối ưu thời tiết và lộ trình di chuyển. Bạn có thể xem thêm gợi ý AI hoặc tự chỉnh sửa bất kỳ lúc nào.`;
      }
    }
  }

  function renderChecklist(trip) {
    if (!checklistSection || !checklistListEl) return;
    const list = Array.isArray(trip.checklist) ? trip.checklist : [];
    if (list.length === 0) {
      checklistSection.style.display = 'none';
      return;
    }

    checklistSection.style.display = 'flex';
    const doneCount = list.filter((c) => c.checked).length;
    if (checklistCountEl) {
      checklistCountEl.textContent = `${doneCount}/${list.length} đã chuẩn bị`;
    }

    checklistListEl.innerHTML = list.map((item) => `
      <label class="itin-checklist-row ${item.checked ? 'is-checked' : ''}">
        <input type="checkbox" class="itin-checklist-cb" data-chk-id="${escapeHtml(item.checklist_id)}" ${item.checked ? 'checked' : ''}>
        <div class="itin-checklist-body">
          <div class="itin-checklist-top">
            <span class="itin-checklist-label">${escapeHtml(item.label)}</span>
            <span class="itin-checklist-cat">${escapeHtml(item.category || 'Chuẩn bị')}</span>
          </div>
          ${item.reason ? `<div class="itin-checklist-reason">${escapeHtml(item.reason)}</div>` : ''}
        </div>
      </label>
    `).join('');

    checklistListEl.querySelectorAll('.itin-checklist-cb').forEach((cb) => {
      cb.addEventListener('change', () => {
        const id = cb.dataset.chkId;
        const target = (activeTrip.checklist || []).find((c) => c.checklist_id === id);
        if (target) {
          target.checked = cb.checked;
          tripsService.saveActiveTrip(activeTrip);
          renderChecklist(activeTrip);
        }
      });
    });
  }

  btnPrevDay?.addEventListener('click', () => {
    if (!activeTrip?.days?.length) return;
    activeDayIndex = Math.max(0, activeDayIndex - 1);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
  });

  btnNextDay?.addEventListener('click', () => {
    if (!activeTrip?.days?.length) return;
    activeDayIndex = Math.min(activeTrip.days.length - 1, activeDayIndex + 1);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
  });

  // Lắng nghe cập nhật lịch trình trực tiếp từ Smart Notice (resolve-conflict)
  document.addEventListener('tripwise:trip-updated', (e) => {
    const updated = e.detail?.trip;
    if (!updated) return;
    activeTrip = updated;
    wireNavigationLinks(activeTrip);
    renderTripHeader(activeTrip);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
    renderChecklist(activeTrip);
  });

  (async () => {
    try {
      const params = new URLSearchParams(window.location.search);
      const tripId = params.get('trip_id') || '';
      const { trip } = await tripsService.getActiveTripOrById(tripId);
      activeTrip = trip;
      activeDayIndex = 0;
      wireNavigationLinks(trip);
      renderTripHeader(trip);
      renderDayTrack(trip);
      renderActiveDayTimeline(trip, activeDayIndex);
      renderChecklist(trip);
    } catch (err) {
      console.warn('[itinerary.js] Lỗi tải lịch trình:', err?.message || err);
    }
  })();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initItineraryPage);
} else {
  initItineraryPage();
}
