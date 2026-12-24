import { rainPanel } from './rain-options.js';
/**
 * // Đường dẫn: frontend/src/js/features/trips/itinerary.js
 * TripWise - Official Active Itinerary Screen Controller (src/screens/trip/itinerary.html)
 * Render động toàn bộ lịch trình ACTIVE (ngày, timeline, ghi chú văn hóa, checklist bền vững)
 * và truyền trip_id xuyên suốt các liên kết điều hướng (map, edit_plan, budget, suggestion).
 */

import { requireAuth, escapeHtml, sanitizeImageUrl } from '../../core/auth-storage.js';
import {
  tripsService,
  formatTripCost,
  evaluateBudgetDisplayModel,
  isTripStatusEditable
} from '../../services/trips.service.js';
import { MOCK_EXPLORE_PLACES } from '../../services/mock-data.js';
import clockIconUrl from '../../../images/icons/icon-clock.svg';
import {
  renderTripLogisticsCard,
  buildChronologicalDayEntries,
  renderFixedEventMilestoneHtml
} from './logistics-renderer.js';
import '../auth/session-sync.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';
import { enhanceSelectWithMapsDropdown } from '../../components/custom-select.js';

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

const OPENING_HOURS_LOOKUP = new Map([
  ['dinh iii bảo đại', '07:00 - 17:30'],
  ['chợ đêm đà lạt', '17:00 - 23:00'],
  ['chợ đà lạt', '06:00 - 22:00'],
  ...(Array.isArray(MOCK_EXPLORE_PLACES?.items) ? MOCK_EXPLORE_PLACES.items : [])
    .filter((s) => s?.place_name && s?.opening_hours)
    .map((s) => [String(s.place_name).trim().toLowerCase(), String(s.opening_hours).trim()])
]);

function resolveItemOpeningHours(item) {
  const direct = String(item?.opening_hours || item?.open_hours || item?.hours || '').trim();
  if (direct) return direct;
  const key = String(item?.place_name || '').trim().toLowerCase();
  if (key && OPENING_HOURS_LOOKUP.has(key)) {
    return OPENING_HOURS_LOOKUP.get(key);
  }
  return '07:30 - 21:00';
}

function formatVnd(amount) {
  return formatTripCost(amount);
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
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;
  const tripNameEl = document.querySelector('.trip-name-txt');
  const tripSwitcherWrap = document.getElementById('itineraryTripSwitcherWrap');
  const tripSwitcherSelect = document.getElementById('itineraryTripSwitcher');
  const tripMetaBarEl = document.getElementById('itineraryMetaSummary');
  const shareSubtitleEl = document.querySelector('.share-subtitle');
  const monthTextEl = document.querySelector('.current-month-txt');
  const weekDatesTrack = document.getElementById('itineraryWeekDatesTrack') || document.querySelector('.week-dates-track');
  const dayHeadingEl = document.querySelector('.day-heading-txt');
  const weatherSpanEl = document.querySelector('.weather-badge-box span');
  const timelineContainer = document.getElementById('itineraryTimelineContainer') || document.querySelector('.timeline-track-container');

  const aiBox = document.getElementById('aiReplanningBox');
  const btnHeaderEdit = document.getElementById('btnEditItinerary');
  const tabBudgetLink = document.getElementById('tabBudgetLink');
  const tabItineraryLink = document.getElementById('tabItineraryLink');
  const navMapLink = document.getElementById('navMapLink');
  const navBottomItineraryLink = document.querySelector('.dock-btn-row[data-tab="itinerary"]');
  const groupBarEl = document.getElementById('itineraryGroupBar');
  const monthSelectorBarEl = document.querySelector('.month-selector-bar');
  const dayWeatherBarEl = document.querySelector('.day-weather-bar');

  const checklistSection = document.getElementById('itineraryChecklistSection');
  const checklistCountEl = document.getElementById('itineraryChecklistCount');
  const checklistListEl = document.getElementById('itineraryChecklistList');
  const logisticsSection = document.getElementById('itineraryLogisticsSection');
  const btnToggleChecklistCollapse = document.getElementById('btnToggleChecklistCollapse');
  const btnAddChecklistItem = document.getElementById('btnAddChecklistItem');
  const checklistAddForm = document.getElementById('itineraryChecklistAddForm');
  const inputNewChecklistLabel = document.getElementById('inputNewChecklistLabel');
  const btnCancelAddChecklist = document.getElementById('btnCancelAddChecklist');

  const btnPrevDay = document.getElementById('btnItineraryPrevDay');
  const btnNextDay = document.getElementById('btnItineraryNextDay');

  let activeTrip = null;
  let activeDayIndex = 0;
  const rain = rainPanel(
    aiBox,
    weatherSpanEl,
    () => ({
      trip: activeTrip,
      day: activeTrip?.days?.[activeDayIndex]
    }),
    { onToast: showToast }
  );
  let isChecklistCollapsed = true;
  let isChecklistSyncing = false;
  const expandedItemIds = new Set();

  async function handleBookingStatusChange(target, nextStatus, prevStatus, selectEl, bookingId = '') {
    if (!activeTrip?.trip_id || !target) return;
    if (selectEl) selectEl.disabled = true;
    try {
      const res = await tripsService.updateTripBookingStatus(activeTrip.trip_id, target, nextStatus, {
        booking_id: bookingId || undefined
      });
      if (res?.updated_trip || res?.trip) {
        activeTrip = res.updated_trip || res.trip;
      }
      renderTripLogisticsCard(logisticsSection, activeTrip, {
        editableBooking: true,
        onBookingChange: handleBookingStatusChange
      });
      renderChecklist(activeTrip);
      showToast('Đã cập nhật trạng thái đặt vé/phòng.', 'success', 2200);
    } catch (err) {
      if (selectEl) {
        selectEl.value = prevStatus;
        selectEl.disabled = false;
      }
      renderTripLogisticsCard(logisticsSection, activeTrip, {
        editableBooking: true,
        onBookingChange: handleBookingStatusChange
      });
      showToast(err?.message || 'Không thể lưu trạng thái đặt chỗ lên máy chủ. Đã hoàn tác.', 'error', 3600);
    }
  }

  function buildEditPlanUrl(trip = activeTrip, dayIdx = activeDayIndex) {
    if (!trip?.trip_id) return 'edit_plan.html?tab=manual';
    const days = Array.isArray(trip.days) ? trip.days : [];
    const currentDay = days[dayIdx] || days[0];
    const qs = new URLSearchParams({
      trip_id: trip.trip_id,
      tab: 'manual',
      day: String(currentDay?.day_number || dayIdx + 1),
      return_to: 'itinerary'
    });
    if (currentDay?.date) qs.set('date', currentDay.date);
    return `edit_plan.html?${qs.toString()}`;
  }

  function syncCurrentDayUrl(trip = activeTrip, dayIdx = activeDayIndex) {
    if (!trip?.trip_id) return;
    const days = Array.isArray(trip.days) ? trip.days : [];
    const currentDay = days[dayIdx] || days[0];
    const dayNum = currentDay?.day_number || dayIdx + 1;
    try {
      const nextUrl = new URL(window.location.href);
      nextUrl.searchParams.set('trip_id', trip.trip_id);
      nextUrl.searchParams.set('day', String(dayNum));
      window.history.replaceState(null, '', nextUrl.toString());
    } catch {
      // Ignore history errors
    }
  }

  function wireNavigationLinks(trip) {
    const tid = encodeURIComponent(trip?.trip_id || '');
    const days = Array.isArray(trip?.days) ? trip.days : [];
    const currentDay = days[activeDayIndex] || days[0];
    const dayNum = currentDay?.day_number || activeDayIndex + 1;
    const suffix = tid ? `?trip_id=${tid}` : '';
    const suffixWithDay = tid ? `?trip_id=${tid}&day=${encodeURIComponent(dayNum)}` : '';

    if (tabItineraryLink) tabItineraryLink.href = `itinerary.html${suffixWithDay}`;
    if (navBottomItineraryLink) navBottomItineraryLink.href = `itinerary.html${suffixWithDay}`;
    if (tabBudgetLink) tabBudgetLink.href = `../finance/budget.html${suffix}`;
    if (navMapLink) navMapLink.href = `map.html${suffixWithDay}`;

    const editHref = buildEditPlanUrl(trip, activeDayIndex);
    const editable = isTripStatusEditable(trip);

    if (btnHeaderEdit) {
      btnHeaderEdit.style.display = editable ? 'inline-flex' : 'none';
      btnHeaderEdit.disabled = !editable;
      btnHeaderEdit.dataset.editHref = editHref;
      btnHeaderEdit.setAttribute('aria-label', `Chỉnh sửa lịch trình Ngày ${dayNum}`);
      btnHeaderEdit.setAttribute('title', `Chỉnh sửa lịch trình Ngày ${dayNum}`);
      btnHeaderEdit.onclick = () => {
        if (!isTripStatusEditable(activeTrip)) return;
        window.location.href = buildEditPlanUrl(activeTrip, activeDayIndex);
      };
    }

    document.querySelectorAll('.loved-add-link').forEach((link) => {
      link.href = editHref;
      link.style.display = editable ? '' : 'none';
    });
  }

  function formatTripBadgeLabel(status) {
    const s = String(status || '').toUpperCase();
    if (s === 'COMPLETED' || s === 'DONE') return { text: 'Hoàn thành', variant: 'done' };
    if (s === 'DRAFT') return { text: 'Nháp', variant: 'muted' };
    return { text: 'Đang đi', variant: 'active' };
  }

  function renderTripSwitcher(trip) {
    if (!tripSwitcherWrap || !tripSwitcherSelect) return;
    const history = tripsService.getTripsHistory();
    const seen = new Set();
    const options = [];

    const pushTripOpt = (t) => {
      if (!t?.trip_id || seen.has(t.trip_id)) return;
      seen.add(t.trip_id);
      const dates =
        t.start_date && t.end_date
          ? `${formatDateVN(t.start_date)} – ${formatDateVN(t.end_date)}`
          : `${t.days?.length || 1} ngày`;
      const badge = formatTripBadgeLabel(t.status);
      options.push({
        trip_id: t.trip_id,
        title: t.title || t.destination || 'Chuyến đi',
        dates,
        badgeText: badge.text,
        badgeVariant: badge.variant
      });
    };

    pushTripOpt(trip);
    history.forEach(pushTripOpt);

    if (options.length === 0) {
      tripSwitcherWrap.style.display = 'none';
      return;
    }

    tripSwitcherWrap.style.display = 'flex';
    tripSwitcherSelect.disabled = false;
    tripSwitcherSelect.innerHTML = options
      .map(
        (opt) =>
          `<option value="${escapeHtml(opt.trip_id)}" data-subtitle="${escapeHtml(opt.dates)}" data-badge="${escapeHtml(opt.badgeText)}" data-badge-variant="${escapeHtml(opt.badgeVariant)}" ${opt.trip_id === trip?.trip_id ? 'selected' : ''}>${escapeHtml(opt.title)}</option>`
      )
      .join('');

    enhanceSelectWithMapsDropdown(tripSwitcherSelect, {
      anchorEl: tripSwitcherWrap,
      placeholder: 'Chọn chuyến đi'
    });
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
      const budgetModel = evaluateBudgetDisplayModel(trip);
      const peopleText = `${trip.num_people || 1} người`;
      const routeText = trip.origin_city ? `${trip.origin_city} → ${trip.destination}` : (trip.destination || '');
      const budgetSnippet =
        totalBudget > 0
          ? `<span>Ngân sách: <strong>${escapeHtml(formatVnd(totalBudget))}</strong> · ${escapeHtml(budgetModel.remainingLabel)}</span>`
          : '';
      tripMetaBarEl.innerHTML = `
        <div class="itin-meta-row">
          ${statusBadge}
          <span class="itin-meta-dest">${escapeHtml(routeText)}</span>
          <span class="itin-meta-sep">•</span>
          <span>${escapeHtml(peopleText)}</span>
        </div>
        <div class="itin-meta-subrow">
          <span>${escapeHtml(dateSpan)}</span>
          ${budgetSnippet}
        </div>
      `;
    }
    renderTripLogisticsCard(logisticsSection, trip, {
      editableBooking: true,
      onBookingChange: handleBookingStatusChange
    });
  }

  function renderDayTrack(trip) {
    if (!weekDatesTrack) return;
    const days = Array.isArray(trip.days) ? trip.days : [];
    if (days.length === 0) return;

    const SHORT_WEEKDAYS_VN = ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7'];
    if (activeDayIndex >= days.length) activeDayIndex = 0;

    weekDatesTrack.classList.toggle('is-compact-grid', days.length <= 4);
    weekDatesTrack.innerHTML = days.map((dayObj, idx) => {
      const d = parseIsoDate(dayObj.date);
      const dayNum = d ? d.getDate() : dayObj.day_number;
      const dow = d ? SHORT_WEEKDAYS_VN[d.getDay()] : `N${dayObj.day_number}`;
      const isActive = idx === activeDayIndex;
      return `
        <button type="button" class="date-pill-item ${isActive ? 'active' : ''}" data-day-index="${idx}" data-day-number="${dayObj.day_number}" aria-pressed="${isActive ? 'true' : 'false'}">
          <span class="dow">${escapeHtml(dow)}</span>
          <span class="num">${escapeHtml(dayNum)}</span>
          <span class="indicator-dot"></span>
        </button>
      `;
    }).join('');

    weekDatesTrack.querySelectorAll('.date-pill-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeDayIndex = parseInt(btn.dataset.dayIndex, 10) || 0;
        syncCurrentDayUrl(activeTrip, activeDayIndex);
        wireNavigationLinks(activeTrip);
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
      if (wf && typeof wf === 'object' && wf.temp_max_c !== null && wf.temp_max_c !== undefined) {
        weatherSpanEl.textContent = `${wf.temp_max_c}°C`;
        if (wf.condition) {
          weatherSpanEl.parentElement?.setAttribute('title', wf.condition);
        }
      } else if (typeof wf === 'string' && wf.trim()) {
        weatherSpanEl.textContent = wf.trim();
      } else {
        weatherSpanEl.textContent = 'Chưa có dự báo';
        weatherSpanEl.parentElement?.setAttribute('title', 'Chưa có dữ liệu thời tiết cho ngày này');
      }
    }

    rain.render(dayObj);
    const warningsByItem = new Map();
    (trip.feasibility_warnings || []).forEach((w) => {
      if (w.item_id) warningsByItem.set(w.item_id, w);
    });

    if (timelineContainer) {
      const items = Array.isArray(dayObj.items) ? dayObj.items : [];
      const tid = encodeURIComponent(trip.trip_id || '');
      const entries = buildChronologicalDayEntries(trip, dayObj);

      const isTransportOnly =
        String(dayObj.day_type || '').toUpperCase() === 'TRANSPORT_ONLY' ||
        (Array.isArray(trip.transport_only_days) && trip.transport_only_days.includes(Number(dayObj.day_number)));

      if (entries.length === 0 && !isTransportOnly) {
        renderEmptyState(timelineContainer, {
          title: `Ngày ${dayObj.day_number} chưa có điểm dừng`,
          description: 'Bạn có thể thêm địa điểm văn hóa, ẩm thực từ mục Khám phá hoặc chỉnh sửa thủ công.',
          icon: 'mapPin',
          actionLabel: 'Khám phá & Thêm điểm',
          onAction: () => {
            const datePart = dayObj.date ? `&date=${encodeURIComponent(dayObj.date)}` : '';
            window.location.href = `suggestion.html?trip_id=${tid}&day=${dayObj.day_number}${datePart}&mode=add&return_to=itinerary`;
          },
          compact: true
        });
        document.dispatchEvent(
          new CustomEvent('tripwise:itinerary-rendered', {
            detail: { trip, dayIndex: dayIdx, dayObj }
          })
        );
        return;
      }

      let html = '';
      if (items.length > 0) {
        html += '<div class="timeline-axis-line" aria-hidden="true"></div>';
      }

      let stopSeq = 0;
      entries.forEach((entry) => {
        if (entry.kind === 'fixed_event') {
          html += renderFixedEventMilestoneHtml(entry.data);
          return;
        }
        const item = entry.data;
        const isFirst = stopSeq === 0;
        stopSeq += 1;
        const costText = formatTripCost(item.estimated_cost);
        const openingHours = resolveItemOpeningHours(item);
        const imgSrc = sanitizeImageUrl(item.image_url, FALLBACK_IMAGE);
        const mapHref = `map.html?trip_id=${tid}&day=${encodeURIComponent(dayObj.day_number)}&place_id=${encodeURIComponent(item.place_id || item.item_id || '')}`;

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
                ${Number(item.travel_time_minutes) > 0 ? `<span class="itin-travel-pill">${Number(item.travel_time_minutes)}p di chuyển</span>` : ''}
              </div>
              <div class="timeline-card-dest-row">
                <div class="itin-card-title-wrap">
                  <h2 class="${isFirst ? 'timeline-card-title-lg' : 'timeline-card-title-md'}">${escapeHtml(item.place_name)}</h2>
                  ${item.address ? `<div class="itin-card-address">${escapeHtml(item.address)}</div>` : ''}
                </div>
                <img src="${escapeHtml(imgSrc)}" alt="${escapeHtml(item.place_name)}" class="timeline-card-photo" onerror="this.src='${FALLBACK_IMAGE}'">
              </div>
              <div class="timeline-card-hours-row">
                <div class="timeline-info-chip">
                  <img src="${clockIconUrl}" alt="" width="14" height="14" class="itin-clock-icon" aria-hidden="true">
                  <span>${escapeHtml(openingHours)}</span>
                </div>
              </div>
              <div class="timeline-card-bottom-info">
                <div class="timeline-info-chip">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#162844" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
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
      clearLoadingState(timelineContainer);
      document.dispatchEvent(
        new CustomEvent('tripwise:itinerary-rendered', {
          detail: { trip, dayIndex: dayIdx, dayObj }
        })
      );
    }

  }


  function setChecklistCollapsed(collapsed) {
    isChecklistCollapsed = Boolean(collapsed);
    if (checklistSection) {
      checklistSection.classList.toggle('is-collapsed', isChecklistCollapsed);
    }
    if (btnToggleChecklistCollapse) {
      btnToggleChecklistCollapse.setAttribute('aria-expanded', isChecklistCollapsed ? 'false' : 'true');
      btnToggleChecklistCollapse.title = isChecklistCollapsed ? 'Mở rộng danh sách' : 'Thu gọn danh sách';
      btnToggleChecklistCollapse.setAttribute(
        'aria-label',
        isChecklistCollapsed ? 'Mở rộng danh sách checklist' : 'Thu gọn danh sách checklist'
      );
    }
  }

  function setChecklistAddFormOpen(open) {
    const shouldOpen = Boolean(open);
    if (shouldOpen && isChecklistCollapsed) {
      setChecklistCollapsed(false);
    }
    if (checklistAddForm) {
      checklistAddForm.style.display = shouldOpen ? 'flex' : 'none';
    }
    if (btnAddChecklistItem) {
      btnAddChecklistItem.classList.toggle('is-active', shouldOpen);
      btnAddChecklistItem.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
    }
    if (shouldOpen && inputNewChecklistLabel) {
      inputNewChecklistLabel.focus();
    } else if (!shouldOpen && inputNewChecklistLabel) {
      inputNewChecklistLabel.value = '';
    }
  }

  btnToggleChecklistCollapse?.addEventListener('click', () => {
    setChecklistCollapsed(!isChecklistCollapsed);
  });

  btnAddChecklistItem?.addEventListener('click', () => {
    const currentlyOpen = checklistAddForm && checklistAddForm.style.display !== 'none';
    setChecklistAddFormOpen(!currentlyOpen);
  });

  btnCancelAddChecklist?.addEventListener('click', () => {
    setChecklistAddFormOpen(false);
  });

  async function syncChecklistChange(nextChecklist, prevChecklist, successMsg = '') {
    if (!activeTrip) return false;
    isChecklistSyncing = true;
    activeTrip.checklist = nextChecklist;
    renderChecklist(activeTrip);

    try {
      const res = await tripsService.updateTripChecklist(activeTrip.trip_id, nextChecklist);
      if (res?.trip) {
        activeTrip = res.trip;
      } else if (Array.isArray(res?.checklist)) {
        activeTrip.checklist = res.checklist;
      }
      isChecklistSyncing = false;
      renderChecklist(activeTrip);
      if (successMsg) showToast(successMsg, 'success', 2000);
      return true;
    } catch (err) {
      activeTrip.checklist = prevChecklist;
      isChecklistSyncing = false;
      renderChecklist(activeTrip);
      showToast(
        err?.message || 'Không thể đồng bộ checklist lên máy chủ. Đã hoàn tác thay đổi.',
        'error',
        3600
      );
      return false;
    }
  }

  checklistAddForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!activeTrip || isChecklistSyncing) return;
    const rawLabel = (inputNewChecklistLabel?.value || '').trim();
    if (!rawLabel) {
      showToast('Vui lòng nhập tên vật dụng cần chuẩn bị.', 'warning', 2000);
      inputNewChecklistLabel?.focus();
      return;
    }

    const prevChecklist = (activeTrip.checklist || []).map((c) => ({ ...c }));
    const nextChecklist = [
      ...prevChecklist,
      {
        checklist_id: `chk_custom_${Date.now()}`,
        category: 'Tự thêm',
        label: rawLabel,
        reason: '',
        checked: false,
        is_custom: true
      }
    ];

    const ok = await syncChecklistChange(nextChecklist, prevChecklist, `Đã thêm "${rawLabel}" vào checklist.`);
    if (ok) {
      setChecklistAddFormOpen(false);
    }
  });

  function renderChecklist(trip) {
    if (!checklistSection || !checklistListEl) return;
    const list = Array.isArray(trip.checklist) ? trip.checklist : [];

    checklistSection.style.display = 'flex';
    setChecklistCollapsed(isChecklistCollapsed);

    const doneCount = list.filter((c) => c.checked).length;
    if (checklistCountEl) {
      checklistCountEl.textContent = `${doneCount}/${list.length} đã chuẩn bị`;
    }

    if (list.length === 0) {
      checklistListEl.innerHTML = '<div class="itin-checklist-empty-hint">Chưa có vật dụng nào. Nhấn dấu + để tự thêm vật dụng bạn cần.</div>';
      return;
    }

    checklistListEl.innerHTML = list.map((item) => `
      <label class="itin-checklist-row ${item.checked ? 'is-checked' : ''}">
        <input type="checkbox" class="itin-checklist-cb" data-chk-id="${escapeHtml(item.checklist_id)}" ${item.checked ? 'checked' : ''} ${isChecklistSyncing ? 'disabled' : ''}>
        <div class="itin-checklist-body">
          <div class="itin-checklist-top">
            <span class="itin-checklist-label">${escapeHtml(item.label)}</span>
            <span class="itin-checklist-cat">${escapeHtml(item.category || 'Chuẩn bị')}</span>
          </div>
          ${item.reason ? `<div class="itin-checklist-reason">${escapeHtml(item.reason)}</div>` : ''}
        </div>
        ${item.is_custom || item.category === 'Tự thêm'
          ? `<button type="button" class="itin-checklist-del-btn" data-del-chk-id="${escapeHtml(item.checklist_id)}" title="Xóa vật dụng này" aria-label="Xóa ${escapeHtml(item.label)}" ${isChecklistSyncing ? 'disabled' : ''}>✕</button>`
          : ''}
      </label>
    `).join('');

    checklistListEl.querySelectorAll('.itin-checklist-cb').forEach((cb) => {
      cb.addEventListener('change', async () => {
        if (!activeTrip || isChecklistSyncing) return;
        const id = cb.dataset.chkId;
        const prevChecklist = (activeTrip.checklist || []).map((c) => ({ ...c }));
        const nextChecklist = prevChecklist.map((c) =>
          c.checklist_id === id ? { ...c, checked: cb.checked } : c
        );
        await syncChecklistChange(nextChecklist, prevChecklist);
      });
    });

    checklistListEl.querySelectorAll('.itin-checklist-del-btn').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!activeTrip || isChecklistSyncing) return;
        const id = btn.dataset.delChkId;
        const prevChecklist = (activeTrip.checklist || []).map((c) => ({ ...c }));
        const nextChecklist = prevChecklist.filter((c) => c.checklist_id !== id);
        await syncChecklistChange(nextChecklist, prevChecklist, 'Đã xóa vật dụng khỏi checklist.');
      });
    });
  }

  btnPrevDay?.addEventListener('click', () => {
    if (!activeTrip?.days?.length) return;
    activeDayIndex = Math.max(0, activeDayIndex - 1);
    syncCurrentDayUrl(activeTrip, activeDayIndex);
    wireNavigationLinks(activeTrip);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
  });

  btnNextDay?.addEventListener('click', () => {
    if (!activeTrip?.days?.length) return;
    activeDayIndex = Math.min(activeTrip.days.length - 1, activeDayIndex + 1);
    syncCurrentDayUrl(activeTrip, activeDayIndex);
    wireNavigationLinks(activeTrip);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
  });

  // Lắng nghe cập nhật lịch trình trực tiếp từ Smart Notice / Rain Options
  document.addEventListener('tripwise:trip-updated', (e) => {
    const updated = e.detail?.trip;
    if (!updated) return;
    activeTrip = updated;
    if (Number.isInteger(Number(e.detail?.dayNumber))) {
      const targetIdx = (activeTrip.days || []).findIndex(
        (d) => Number(d.day_number) === Number(e.detail.dayNumber)
      );
      if (targetIdx >= 0) activeDayIndex = targetIdx;
    }
    syncCurrentDayUrl(activeTrip, activeDayIndex);
    wireNavigationLinks(activeTrip);
    if (e.detail?.source !== 'rain-options') {
      rain.refresh(activeTrip);
    }
    renderTripHeader(activeTrip);
    renderTripSwitcher(activeTrip);
    renderDayTrack(activeTrip);
    renderActiveDayTimeline(activeTrip, activeDayIndex);
    renderChecklist(activeTrip);
  });

  tripSwitcherSelect?.addEventListener('change', async () => {
    const selectedId = tripSwitcherSelect.value;
    if (!selectedId || selectedId === activeTrip?.trip_id) return;
    try {
      const nextUrl = new URL(window.location.href);
      nextUrl.searchParams.set('trip_id', selectedId);
      nextUrl.searchParams.delete('day');
      nextUrl.searchParams.delete('saved_place');
      nextUrl.searchParams.delete('saved_action');
      window.history.replaceState({}, '', nextUrl.toString());
    } catch {
      // Ignore history errors
    }
    await loadItinerary(selectedId);
    if (activeTrip) {
      document.dispatchEvent(new CustomEvent('tripwise:trip-updated', { detail: { trip: activeTrip } }));
      showToast(`Đang xem lịch trình: ${activeTrip.title || 'Chuyến đi'}`, 'info', 2200);
    }
  });

  function setItinerarySectionsVisible(visible) {
    const disp = visible ? '' : 'none';
    if (groupBarEl) groupBarEl.style.display = disp;
    if (monthSelectorBarEl) monthSelectorBarEl.style.display = disp;
    if (weekDatesTrack) weekDatesTrack.style.display = disp;
    if (dayWeatherBarEl) dayWeatherBarEl.style.display = disp;
    if (aiBox) aiBox.style.display = 'none';
    if (!visible) {
      if (tripSwitcherWrap) tripSwitcherWrap.style.display = 'none';
      if (tripMetaBarEl) {
        tripMetaBarEl.innerHTML = '';
        tripMetaBarEl.style.display = 'none';
      }
      if (logisticsSection) logisticsSection.style.display = 'none';
      if (checklistSection) checklistSection.style.display = 'none';
      if (shareSubtitleEl) shareSubtitleEl.textContent = 'TripWise';
      if (weekDatesTrack) weekDatesTrack.innerHTML = '';
      if (monthTextEl) monthTextEl.textContent = '';
      if (dayHeadingEl) dayHeadingEl.textContent = '';
    }
  }

  function renderNoTripEmptyState() {
    if (tripNameEl) tripNameEl.textContent = 'Chưa có chuyến đi';
    setItinerarySectionsVisible(false);

    renderEmptyState(timelineContainer, {
      title: 'Chưa có lịch trình nào',
      description: 'Bạn chưa có chuyến đi nào được lưu. Hãy để TripWise AI lập kế hoạch cá nhân hóa ngay nhé!',
      icon: 'compass',
      actionLabel: 'Tạo chuyến đi mới',
      onAction: () => {
        window.location.href = './plan.html';
      }
    });
  }

  async function loadItinerary(explicitTripId = '') {
    setItinerarySectionsVisible(false);
    if (timelineContainer) {
      renderLoadingState(timelineContainer, { message: 'Đang tải lịch trình chuyến đi...', variant: 'skeleton', count: 3 });
    }
    try {
      const params = new URLSearchParams(window.location.search);
      const tripId = explicitTripId || params.get('trip_id') || '';
      const forceEmpty = params.get('empty') === '1';

      if (forceEmpty) {
        activeTrip = null;
        renderNoTripEmptyState();
        return;
      }

      const { trip } = await tripsService.getActiveTripOrById(tripId);
      if (!trip || !Array.isArray(trip.days) || trip.days.length === 0) {
        activeTrip = null;
        renderNoTripEmptyState();
        return;
      }

      activeTrip = trip;
      const requestedDayParam = parseInt(params.get('day') || '', 10);
      const matchedDayIdx = Number.isFinite(requestedDayParam)
        ? trip.days.findIndex((d) => Number(d.day_number) === requestedDayParam)
        : -1;
      activeDayIndex = matchedDayIdx >= 0 ? matchedDayIdx : 0;
      setItinerarySectionsVisible(true);
      if (tripMetaBarEl) tripMetaBarEl.style.display = '';
      wireNavigationLinks(trip);
      renderTripHeader(trip);
      renderTripSwitcher(trip);
      renderDayTrack(trip);
      renderActiveDayTimeline(trip, activeDayIndex);
      rain.refresh(trip);
      const savedId = params.get('saved_place');
      const savedAction = params.get('saved_action') || 'add';
      const activeDayObj = trip.days[activeDayIndex];
      const savedItem = savedId ? activeDayObj?.items?.find((i) => i.place_id === savedId) : null;
      if (savedId && savedItem) {
        const verb =
          savedAction === 'replace'
            ? `Đã thay bằng ${savedItem.place_name} tại`
            : `Đã thêm ${savedItem.place_name} vào`;
        showToast(
          `${verb} ngày ${activeDayObj.day_number}, từ ${savedItem.start_time} đến ${savedItem.end_time}.`,
          'success',
          3200
        );
        params.delete('saved_place');
        params.delete('saved_action');
        try {
          history.replaceState(null, '', '?' + params.toString());
        } catch {}
      } else if (params.get('edited') === '1' && activeDayObj) {
        showToast(`Đã cập nhật lịch trình ngày ${activeDayObj.day_number}.`, 'success', 2600);
        params.delete('edited');
        try {
          history.replaceState(null, '', '?' + params.toString());
        } catch {}
      }
      renderChecklist(trip);
    } catch (err) {
      activeTrip = null;
      if (tripNameEl) tripNameEl.textContent = 'Không thể tải lịch trình';
      setItinerarySectionsVisible(false);
      const msg = err?.message || 'Không thể tải lịch trình lúc này. Vui lòng kiểm tra kết nối và thử lại.';
      console.warn('[itinerary.js] Lỗi tải lịch trình:', msg);
      showToast(msg, 'error');
      renderErrorState(timelineContainer, {
        title: 'Không thể tải lịch trình',
        message: msg,
        onRetry: () => loadItinerary(explicitTripId)
      });
    }
  }

  loadItinerary();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initItineraryPage);
} else {
  initItineraryPage();
}
