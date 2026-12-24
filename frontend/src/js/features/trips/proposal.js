/**
 * // Đường dẫn: frontend/src/js/features/trips/proposal.js
 * TripWise - AI Plan Preview & Re-planning Loop Controller (src/screens/trip/proposal.html)
 * Render động toàn bộ dữ liệu DRAFT và kết nối POST /api/v1/trips/{trip_id}/replan-feedback & /apply.
 */

import { requireAuth, escapeHtml, sanitizeImageUrl } from '../../core/auth-storage.js';
import {
  tripsService,
  formatTripCost,
  renderTrustBadgeHtml,
  evaluateBudgetDisplayModel,
  canManageTrip,
  isTripStatusEditable
} from '../../services/trips.service.js';
import {
  renderTripLogisticsCard,
  buildChronologicalDayEntries,
  renderFixedEventMilestoneHtml
} from './logistics-renderer.js';
import '../../core/config.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  setButtonLoading,
  showToast as showGlobalToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const CATEGORY_META = {
  accommodation: { label: 'Lưu trú', colorClass: 'prop-seg-stay' },
  food: { label: 'Ăn uống', colorClass: 'prop-seg-food' },
  tickets: { label: 'Vé tham quan', colorClass: 'prop-seg-tour' },
  transport: { label: 'Di chuyển', colorClass: 'prop-seg-trans' },
  shopping_cafe: { label: 'Mua sắm/Cà phê', colorClass: 'prop-seg-cafe' },
  contingency: { label: 'Dự phòng', colorClass: 'prop-seg-other' },
  unallocated_other: { label: 'Chi phí khác / chưa phân nhóm', colorClass: 'prop-seg-other' }
};

const ITEM_CATEGORY_LABELS = {
  accommodation: 'Lưu trú',
  food: 'Ẩm thực bản địa',
  tickets: 'Tham quan',
  transport: 'Di chuyển',
  shopping_cafe: 'Cà phê & Mua sắm',
  culture: 'Văn hóa',
  nature: 'Thiên nhiên'
};

const FALLBACK_IMAGE = '../../images/destinations/dest_dalat.png';

function formatVnd(amount) {
  return formatTripCost(amount);
}

function formatShortDate(isoStr) {
  if (!isoStr) return '';
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoStr;
  return `${m[3]}/${m[2]}`;
}

function formatFullDateVN(isoStr) {
  if (!isoStr) return '';
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoStr;
  return `${m[3]}/${m[2]}/${m[1]}`;
}

function getShortDestination(dest) {
  return String(dest || 'Đà Lạt').split(',')[0].trim();
}

function initProposalPage() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;
  const matchBadgeText = document.getElementById('proposalMatchText');
  const statusPillEl = document.getElementById('proposalStatusPill');
  const pageTitleEl = document.getElementById('proposalPageTitle');
  const metaSubtitleEl = document.getElementById('proposalMetaSubtitle');
  const toastEl = document.getElementById('proposalStatusToast');

  // Ticket summary card
  const summaryDestEl = document.getElementById('propSummaryDest');
  const summaryDurationEl = document.getElementById('propSummaryDuration');
  const summaryStayEl = document.getElementById('propSummaryStay');
  const summaryPlacesEl = document.getElementById('propSummaryPlaces');
  const summaryPerPersonEl = document.getElementById('propSummaryPerPerson');
  const logisticsSection = document.getElementById('proposalLogisticsSection');

  // Warnings, Day Tabs, Timeline, Budget, Checklist
  const warningsSection = document.getElementById('proposalWarningsSection');
  const warningsListEl = document.getElementById('proposalWarningsList');
  const dayTabsNav = document.getElementById('proposalDayTabs');
  const weatherTextEl = document.getElementById('weatherText');
  const dayThemeEl = document.getElementById('proposalDayTheme');
  const timelineWrap = document.getElementById('proposalTimelineWrap');

  const budgetValEl = document.getElementById('propBudgetEstimatedVal');
  const budgetTargetEl = document.getElementById('propBudgetTargetVal');
  const budgetSubEl = document.getElementById('propBudgetSubtitle');
  const budgetRemainEl = document.getElementById('propBudgetRemainPill');
  const budgetBarEl = document.getElementById('propBudgetMultiBar');
  const budgetLegendEl = document.getElementById('propBudgetLegendGrid');

  const checklistSection = document.getElementById('proposalChecklistSection');
  const checklistCountEl = document.getElementById('proposalChecklistCount');
  const checklistListEl = document.getElementById('proposalChecklistList');

  // Action Bar & Replan Modal
  const btnOpenReplan = document.getElementById('btnOpenReplanModal');
  const btnApplyProposal = document.getElementById('btnApplyProposal');
  const replanModal = document.getElementById('modalReplanFeedback');
  const btnCloseReplan = document.getElementById('btnCloseReplanModal');
  const btnCancelReplan = document.getElementById('btnCancelReplanModal');
  const replanChipsWrap = document.getElementById('replanReasonChipsWrap');
  const replanTextarea = document.getElementById('replanCustomFeedback');
  const replanErrorEl = document.getElementById('replanFeedbackError');
  const btnSubmitReplan = document.getElementById('btnSubmitReplanFeedback');
  const loadingOverlay = document.getElementById('proposalAiLoadingOverlay');
  const loadingTitleEl = document.getElementById('proposalLoadingTitle');

  let currentTrip = null;
  let activeDayNumber = 1;
  let selectedReasons = new Set();
  let isBusy = false;

  function showToast(message, variant = 'success') {
    if (!toastEl) return;
    if (!message) {
      toastEl.style.display = 'none';
      toastEl.textContent = '';
      return;
    }
    toastEl.textContent = message;
    toastEl.className = `proposal-status-toast ${variant}`;
    toastEl.style.display = 'block';
  }

  function setLoading(loading, title = 'AI đang tái lập lịch trình theo phản hồi của bạn...') {
    isBusy = loading;
    if (loadingTitleEl) loadingTitleEl.textContent = title;
    if (loadingOverlay) {
      loadingOverlay.classList.toggle('active', loading);
      loadingOverlay.setAttribute('aria-hidden', loading ? 'false' : 'true');
    }
    setButtonLoading(btnSubmitReplan, loading, 'Đang tạo phương án...');
    if (btnApplyProposal) {
      btnApplyProposal.classList.toggle('disabled', loading);
      if (loading) {
        btnApplyProposal.setAttribute('aria-busy', 'true');
      } else {
        btnApplyProposal.removeAttribute('aria-busy');
      }
    }
  }

  // ---------------------------------------------------------------------------
  // 1. Render Overview & Ticket Summary
  // ---------------------------------------------------------------------------
  function renderOverview(trip) {
    const daysCount = Array.isArray(trip.days) && trip.days.length > 0 ? trip.days.length : 1;
    const nights = Math.max(0, daysCount - 1);
    const totalStops = (trip.days || []).reduce((acc, d) => acc + (d.items?.length || 0), 0);
    const dm = evaluateBudgetDisplayModel(trip);
    const activeStays = (Array.isArray(trip.accommodation_stays) ? trip.accommodation_stays : trip.stay ? [trip.stay] : []).filter(
      (s) => String(s?.booking_status || '').toUpperCase() !== 'CANCELLED'
    );

    if (matchBadgeText) {
      const hasScore = trip.match_score !== null && trip.match_score !== undefined && Number.isFinite(Number(trip.match_score));
      matchBadgeText.textContent = hasScore ? `${Number(trip.match_score)}% Hợp gu bạn` : 'Chưa có điểm khớp';
    }

    if (statusPillEl) {
      const status = trip.status || 'DRAFT';
      statusPillEl.textContent = status === 'DRAFT' ? `DRAFT · Bản ${trip.revision || 1}` : status;
    }

    if (pageTitleEl) {
      pageTitleEl.textContent = trip.title || 'Lịch trình đề xuất';
    }

    if (metaSubtitleEl) {
      const dateStr = trip.start_date && trip.end_date
        ? `${formatFullDateVN(trip.start_date)} – ${formatFullDateVN(trip.end_date)}`
        : `${daysCount} ngày`;
      const routePrefix = trip.origin_city ? `${trip.origin_city} → ${trip.destination}` : trip.destination;
      metaSubtitleEl.textContent = `${routePrefix} • ${dateStr} • ${trip.num_people || 1} người`;
    }

    if (summaryDestEl) {
      summaryDestEl.textContent = getShortDestination(trip.destination);
    }
    if (summaryDurationEl) {
      summaryDurationEl.textContent = `${daysCount}N${nights}Đ`;
    }
    if (summaryStayEl) {
      if (activeStays.length > 1) {
        summaryStayEl.textContent = `${activeStays.length} Chỗ nghỉ`;
      } else if (activeStays.length === 1) {
        summaryStayEl.textContent = activeStays[0].rooms != null ? `${activeStays[0].rooms} Phòng` : 'Có lưu trú';
      } else {
        summaryStayEl.textContent = 'Tự túc lưu trú';
      }
    }
    if (summaryPlacesEl) {
      summaryPlacesEl.textContent = `${totalStops} Điểm đến`;
    }
    if (summaryPerPersonEl) {
      summaryPerPersonEl.textContent =
        dm.allocatedMin > 0 || dm.hasUnknown
          ? dm.perPersonAllocatedDisplay.replace(/\s*\/người$/i, '')
          : 'Chưa rõ giá';
    }
  }

  // ---------------------------------------------------------------------------
  // 2. Render Feasibility Warnings
  // ---------------------------------------------------------------------------
  function renderWarnings(trip) {
    if (!warningsSection || !warningsListEl) return;
    const warnings = Array.isArray(trip.feasibility_warnings) ? trip.feasibility_warnings : [];

    if (warnings.length === 0) {
      warningsSection.style.display = 'none';
      warningsListEl.innerHTML = '';
      return;
    }

    // Keep blocking issues visible even when the travel notes are collapsed.
    const urgent = [];
    const notes = [];
    for (const w of warnings) {
      if (w.is_blocking || String(w.severity).toUpperCase() === 'HIGH') urgent.push(w);
      else notes.push(w);
    }

    const renderWarning = (w, blocking) => {
      const details = Array.isArray(w.details) ? w.details.filter((d) => String(d || '').trim()) : [];
      const body = details.length > 1
        ? `<ul class="prop-warning-details-list">${details.map((d) => `<li>${escapeHtml(d)}</li>`).join('')}</ul>`
        : `<p class="prop-warning-msg">${escapeHtml(w.message || details[0])}</p>`;
      return `
        <div class="${blocking ? 'prop-warning-card sev-high' : 'prop-note'}">
          <div class="prop-warning-head">
            ${blocking ? '<span class="prop-warning-type">Cần xử lý</span>' : ''}
            <strong class="prop-warning-title">${escapeHtml(w.title)}</strong>
          </div>
          ${body}
          ${w.suggestion ? `<p class="prop-warning-tip">${escapeHtml(w.suggestion)}</p>` : ''}
        </div>
      `;
    };

    let panel = '';
    if (notes.length) {
      const hasMismatch = notes.some((w) => w.category === 'transport_schedule_mismatch');
      const legs = Array.isArray(trip.transport_legs) ? trip.transport_legs : [];
      const times = hasMismatch ? legs.filter((leg) =>
        leg.schedule_time_mismatch && !['CANCELLED', 'NOT_REQUIRED'].includes(leg.booking_status)
        && leg.requested_departure_time && leg.catalog_departure_time
      ).map((leg) => {
        const direction = leg.direction === 'RETURN' ? 'Chiều về' : 'Chiều đi';
        return `${direction} · Bạn chọn ${leg.requested_departure_time}, giờ tham khảo ${leg.catalog_departure_time}`;
      }) : [];
      if (hasMismatch && !times.length) times.push('Giờ xe tham khảo khác giờ bạn chọn');
      panel = `
        <details class="prop-notes" data-warning-details="true">
          <summary>
            <span class="prop-notes-label">Lưu ý chuyến đi (${notes.length})
              ${times.map((line) => `<span class="prop-notes-time">${escapeHtml(line)}</span>`).join('')}
            </span>
          </summary>
          ${notes.map((w) => renderWarning(w, false)).join('')}
        </details>
      `;
    }
    warningsListEl.innerHTML = urgent.map((w) => renderWarning(w, true)).join('') + panel;
    warningsSection.style.display = 'flex';
  }

  // ---------------------------------------------------------------------------
  // 3. Render Day Tabs & Active Day Timeline
  // ---------------------------------------------------------------------------
  function renderDayTabs(trip) {
    if (!dayTabsNav) return;
    const days = Array.isArray(trip.days) ? trip.days : [];
    if (!days.some((d) => d.day_number === activeDayNumber)) {
      activeDayNumber = days[0]?.day_number || 1;
    }

    dayTabsNav.innerHTML = days.map((d) => {
      const isActive = d.day_number === activeDayNumber;
      const shortDate = formatShortDate(d.date);
      const label = shortDate ? `Ngày ${d.day_number} - ${shortDate}` : `Ngày ${d.day_number}`;
      return `
        <button type="button" class="prop-day-tab ${isActive ? 'active' : ''}" data-day="${d.day_number}" aria-pressed="${isActive ? 'true' : 'false'}">
          ${escapeHtml(label)}
        </button>
      `;
    }).join('');

    dayTabsNav.querySelectorAll('.prop-day-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        activeDayNumber = parseInt(tab.dataset.day, 10) || 1;
        syncProposalManualEditLink(currentTrip);
        renderDayTabs(currentTrip);
        renderDayTimeline(currentTrip, activeDayNumber);
      });
    });
  }

  function renderDayTimeline(trip, dayNumber) {
    if (!timelineWrap) return;
    const dayObj = (trip.days || []).find((d) => d.day_number === dayNumber) || trip.days?.[0];
    const items = Array.isArray(dayObj?.items) ? dayObj.items : [];
    const entries = dayObj ? buildChronologicalDayEntries(trip, dayObj) : [];

    if (weatherTextEl) {
      const wf = dayObj?.weather_forecast;
      if (wf && typeof wf === 'object' && wf.temp_max_c !== null && wf.temp_max_c !== undefined) {
        weatherTextEl.textContent = `${wf.temp_max_c}°C`;
        weatherTextEl.parentElement?.setAttribute(
          'title',
          `${wf.condition || 'Dự báo thời tiết'} (${wf.temp_min_c ?? '—'}°C – ${wf.temp_max_c}°C)`
        );
      } else if (typeof wf === 'string' && wf.trim()) {
        weatherTextEl.textContent = wf.trim();
      } else {
        weatherTextEl.textContent = 'Chưa có dự báo';
        weatherTextEl.parentElement?.setAttribute('title', 'Chưa có dữ liệu thời tiết cho ngày này');
      }
    }

    if (dayThemeEl) {
      dayThemeEl.textContent = dayObj?.theme || 'Lịch trình trong ngày';
    }

    const isTransportOnly =
      String(dayObj?.day_type || '').toUpperCase() === 'TRANSPORT_ONLY' ||
      (Array.isArray(trip.transport_only_days) && trip.transport_only_days.includes(Number(dayObj?.day_number || dayNumber)));

    if (!dayObj || (entries.length === 0 && !isTransportOnly)) {
      renderEmptyState(timelineWrap, {
        title: 'Chưa có hoạt động cho ngày này',
        description: 'Bạn có thể tạo lại phương án với AI hoặc quay lại điều chỉnh thông tin chuyến đi.',
        icon: 'compass',
        actionLabel: 'Tạo lại với AI',
        onAction: openReplanModal,
        compact: true
      });
      return;
    }

    const warningsByItem = new Map();
    (trip.feasibility_warnings || []).forEach((w) => {
      if (w.item_id) warningsByItem.set(w.item_id, w);
    });

    let html = '';

    entries.forEach((entry, entryIdx) => {
      if (entry.kind === 'fixed_event') {
        html += renderFixedEventMilestoneHtml(entry.data);
        return;
      }
      const item = entry.data;
      const costText = formatTripCost(item.estimated_cost);
      const trustBadge = renderTrustBadgeHtml(item.data_status || (item.estimated_cost !== null && item.estimated_cost !== undefined ? 'verified' : 'unknown'));
      const catLabel = ITEM_CATEGORY_LABELS[item.category] || item.category || 'Tham quan';
      const itemWarning = warningsByItem.get(item.item_id);
      const imgSrc = sanitizeImageUrl(item.image_url, FALLBACK_IMAGE);
      const durationStr = Number(item.duration_minutes) > 0 ? ` • ${item.duration_minutes} phút` : '';

      html += `
        <article class="prop-timeline-item" data-item-id="${escapeHtml(item.item_id)}">
          <div class="prop-timeline-dot"></div>
          <div class="prop-timeline-card">
            <img src="${escapeHtml(imgSrc)}" alt="${escapeHtml(item.place_name)}" class="prop-card-thumb" onerror="this.src='${FALLBACK_IMAGE}'">
            <div class="prop-card-info">
              <span class="prop-card-time">${escapeHtml(item.start_time)} - ${escapeHtml(item.end_time)}${escapeHtml(durationStr)}</span>
              <h3 class="prop-card-name">${escapeHtml(item.place_name)}</h3>
              ${item.address ? `<div class="prop-card-address">${escapeHtml(item.address)}</div>` : ''}
              <div class="prop-card-tags-row">
                <span class="prop-card-tag">${escapeHtml(costText)}</span>
                <span class="prop-card-tag">${escapeHtml(catLabel)}</span>
                ${trustBadge}
                ${itemWarning ? `
                  <span class="prop-card-tag warning" title="${escapeHtml(itemWarning.message)}">
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                      <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"></path>
                      <line x1="12" x2="12" y1="9" y2="13"></line>
                      <line x1="12" x2="12.01" y1="17" y2="17"></line>
                    </svg>
                    <span>${escapeHtml(itemWarning.title)}</span>
                  </span>` : ''}
              </div>
              ${item.cultural_note ? `<p class="prop-cultural-note">${escapeHtml(item.cultural_note)}</p>` : ''}
            </div>
          </div>
        </article>
      `;

      const nextEntry = entries[entryIdx + 1];
      if (nextEntry && nextEntry.kind === 'stop') {
        const rawNextTravel = nextEntry.data?.travel_time_minutes ?? item.travel_time_minutes;
        const hasTravelMins = rawNextTravel !== null && rawNextTravel !== undefined && Number(rawNextTravel) > 0;
        if (hasTravelMins) {
          html += `
            <div class="prop-transit-step">
              <span class="prop-transit-pill">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                  <circle cx="12" cy="12" r="10"></circle>
                  <polyline points="12 6 12 12 16 14"></polyline>
                </svg>
                <span>${Number(rawNextTravel)} phút di chuyển</span>
              </span>
            </div>
          `;
        }
      }
    });

    timelineWrap.innerHTML = html;
    clearLoadingState(timelineWrap);
  }

  // ---------------------------------------------------------------------------
  // 4. Render 6-Category Budget Breakdown (Authoritative F-R1.1 / F-R1.2)
  // ---------------------------------------------------------------------------
  function renderBudget(trip) {
    const b = trip.budget_summary;
    if (!b) return;
    const dm = evaluateBudgetDisplayModel(trip);

    if (budgetValEl) {
      budgetValEl.textContent = String(dm.allocatedDisplay || '').replace(/\s*\(\+\d+\s+mục chưa rõ giá\)/i, '').trim() || dm.allocatedDisplay;
    }
    if (budgetTargetEl) budgetTargetEl.textContent = formatVnd(dm.totalBudget);
    if (budgetSubEl) {
      if (dm.hasReserves) {
        budgetSubEl.textContent = `${dm.numPeople} người • Dự chi: ${dm.expectedDisplay} (${dm.perPersonExpectedDisplay}) • Đã phân bổ (gồm dự phòng): ${dm.allocatedDisplay} (${dm.perPersonAllocatedDisplay})`;
      } else {
        budgetSubEl.textContent = `${dm.numPeople} người • Dự kiến/người: ${dm.perPersonAllocatedDisplay}`;
      }
    }

    if (budgetRemainEl) {
      budgetRemainEl.textContent = dm.remainingLabel;
      budgetRemainEl.classList.toggle('over-budget', dm.isDefiniteOver || dm.isRangeCrossing);
    }

    const categories = Array.isArray(b.categories) ? b.categories : [];
    const accommodations = Array.isArray(trip.accommodations) ? trip.accommodations : [];
    const transportLegs = Array.isArray(trip.transport_legs) ? trip.transport_legs : [];
    const hasUnknownAccommodation = accommodations.some(
      (s) => String(s.cost_status || '').toUpperCase() === 'UNKNOWN' || (s.total_cost == null && s.total_cost_min == null)
    );
    const hasUnknownTransport = transportLegs.some(
      (t) => String(t.cost_status || '').toUpperCase() === 'UNKNOWN' || (t.total_cost == null && t.total_cost_min == null)
    );
    if (budgetBarEl) {
      budgetBarEl.innerHTML = categories.map((cat) => {
        const meta = CATEGORY_META[cat.key] || { colorClass: 'prop-seg-other' };
        return `<div class="${meta.colorClass}" style="width: ${cat.percentage || 0}%;" title="${escapeHtml(cat.label)}: ${formatVnd(cat.estimated)} (${cat.percentage}%)"></div>`;
      }).join('');
    }

    if (budgetLegendEl) {
      let legendHtml = categories.map((cat) => {
        const meta = CATEGORY_META[cat.key] || { label: cat.label, colorClass: 'prop-seg-other' };
        const estNum = Number(cat.estimated || 0);
        let amountText = formatVnd(estNum);
        if (estNum === 0) {
          if (cat.key === 'accommodation' && hasUnknownAccommodation) {
            amountText = 'Chưa rõ giá';
          } else if (cat.key === 'transport' && hasUnknownTransport) {
            amountText = 'Chưa rõ giá';
          } else {
            amountText = '0 đ';
          }
        }
        return `
          <div class="prop-legend-item" data-category-key="${escapeHtml(cat.key)}">
            <div class="prop-legend-left">
              <span class="prop-legend-dot ${meta.colorClass}"></span>
              <span>${escapeHtml(cat.label || meta.label)} (${cat.percentage}%)</span>
            </div>
            <span class="prop-legend-amount">${escapeHtml(amountText)}</span>
          </div>
        `;
      }).join('');
      const missingCount = Number(b.unknown_cost_items_count ?? b.unknown_cost_count ?? 0);
      const hasUncertainPrice = Boolean(dm.hasUnknown || dm.isUncertainUnbounded || b.has_unknown_costs || missingCount > 0);
      if (hasUncertainPrice) {
        const shortNote =
          missingCount > 0
            ? `Còn ${missingCount} khoản chưa rõ giá — mức còn lại là ước tính tối đa.`
            : 'Một số khoản chưa rõ giá — mức còn lại là ước tính tối đa.';
        legendHtml += `<div class="prop-legend-item prop-budget-missing-note" style="grid-column:1/-1;font-size:11.5px;color:#92400E;"><span>${escapeHtml(shortNote)}</span></div>`;
      }
      budgetLegendEl.innerHTML = legendHtml;
    }
  }

  // ---------------------------------------------------------------------------
  // 5. Render Interactive Checklist
  // ---------------------------------------------------------------------------
  function renderChecklist(trip) {
    if (!checklistSection || !checklistListEl) return;
    const list = Array.isArray(trip.checklist) ? trip.checklist : [];
    if (list.length === 0) {
      checklistSection.style.display = 'none';
      return;
    }

    checklistSection.style.display = 'flex';
    const checkedCount = list.filter((c) => c.checked).length;
    if (checklistCountEl) {
      checklistCountEl.textContent = `${checkedCount}/${list.length} đã chuẩn bị`;
    }

    checklistListEl.innerHTML = list.map((item) => `
      <label class="prop-checklist-row ${item.checked ? 'is-checked' : ''}">
        <input type="checkbox" class="prop-checklist-checkbox" data-chk-id="${escapeHtml(item.checklist_id)}" ${item.checked ? 'checked' : ''}>
        <div class="prop-checklist-body">
          <div class="prop-checklist-top">
            <span class="prop-checklist-label">${escapeHtml(item.label)}</span>
            <span class="prop-checklist-cat">${escapeHtml(item.category || 'Chuẩn bị')}</span>
          </div>
          ${item.reason ? `<div class="prop-checklist-reason">${escapeHtml(item.reason)}</div>` : ''}
        </div>
      </label>
    `).join('');

    checklistListEl.querySelectorAll('.prop-checklist-checkbox').forEach((cb) => {
      cb.addEventListener('change', () => {
        const id = cb.dataset.chkId;
        const target = (currentTrip.checklist || []).find((c) => c.checklist_id === id);
        if (target) {
          target.checked = cb.checked;
          tripsService.saveDraftTrip(currentTrip);
          renderChecklist(currentTrip);
        }
      });
    });
  }

  // ---------------------------------------------------------------------------
  // 6. Render Replan Reason Chips & Handle Replan Feedback Modal
  // ---------------------------------------------------------------------------
  function renderReplanChips(trip) {
    if (!replanChipsWrap) return;
    const chips = Array.isArray(trip.rejection_reason_chips) && trip.rejection_reason_chips.length > 0
      ? trip.rejection_reason_chips
      : ['Phòng chưa đủ rộng', 'Không gian chưa chill', 'Quá đông đúc', 'Di chuyển hơi dày'];

    replanChipsWrap.innerHTML = chips.map((reason) => {
      const isSelected = selectedReasons.has(reason);
      return `
        <button type="button" class="replan-reason-chip ${isSelected ? 'selected' : ''}" data-reason="${escapeHtml(reason)}" aria-pressed="${isSelected ? 'true' : 'false'}">
          ${escapeHtml(reason)}
        </button>
      `;
    }).join('');

    replanChipsWrap.querySelectorAll('.replan-reason-chip').forEach((btn) => {
      btn.addEventListener('click', () => {
        const reason = btn.dataset.reason;
        if (selectedReasons.has(reason)) {
          selectedReasons.delete(reason);
          btn.classList.remove('selected');
          btn.setAttribute('aria-pressed', 'false');
        } else {
          selectedReasons.add(reason);
          btn.classList.add('selected');
          btn.setAttribute('aria-pressed', 'true');
        }
        if (replanErrorEl) {
          replanErrorEl.textContent = '';
          replanErrorEl.style.display = 'none';
        }
      });
    });
  }

  function openReplanModal() {
    if (!replanModal || !currentTrip) return;
    selectedReasons = new Set();
    if (replanTextarea) replanTextarea.value = '';
    if (replanErrorEl) {
      replanErrorEl.textContent = '';
      replanErrorEl.style.display = 'none';
    }
    renderReplanChips(currentTrip);
    replanModal.classList.add('active');
    replanModal.setAttribute('aria-hidden', 'false');
  }

  function closeReplanModal() {
    if (!replanModal) return;
    replanModal.classList.remove('active');
    replanModal.setAttribute('aria-hidden', 'true');
  }

  function getFallbackInfoNotice(trip) {
    const src = String(trip?.generation_source || trip?.generation_diagnostics?.generation_source || '').toUpperCase();
    if (!src || src === 'GEMINI' || src === 'NONE') return '';
    return 'TripWise đã dùng lịch trình gợi ý phù hợp với chuyến đi của bạn.';
  }

  const budgetCardEl = document.getElementById('proposalBudgetCard');
  const manualEditLinkEl = document.querySelector('.btn-proposal-edit-link');
  const subheadRowEl = document.querySelector('.proposal-subhead-row');
  const summaryTicketEl = document.querySelector('.proposal-summary-card');
  const bottomBarEl = document.querySelector('.proposal-bottom-bar');

  function setProposalSectionsVisible(visible) {
    const disp = visible ? '' : 'none';
    if (summaryTicketEl) summaryTicketEl.style.display = disp;
    if (dayTabsNav) dayTabsNav.style.display = disp;
    if (subheadRowEl) subheadRowEl.style.display = disp;
    if (budgetCardEl) budgetCardEl.style.display = disp;
    if (checklistSection) checklistSection.style.display = disp;
    if (bottomBarEl) bottomBarEl.style.display = disp;
    if (!visible) {
      if (logisticsSection) logisticsSection.style.display = 'none';
      if (warningsSection) warningsSection.style.display = 'none';
    }
  }

  function syncProposalManualEditLink(trip) {
    if (!manualEditLinkEl || !trip?.trip_id) return;
    const editable = isTripStatusEditable(trip);
    manualEditLinkEl.style.display = editable ? '' : 'none';
    const dayObj = (trip.days || []).find((d) => Number(d.day_number) === Number(activeDayNumber)) || trip.days?.[0];
    const qs = new URLSearchParams({
      trip_id: trip.trip_id,
      tab: 'manual',
      day: String(dayObj?.day_number || activeDayNumber || 1),
      return_to: 'proposal'
    });
    if (dayObj?.date) qs.set('date', dayObj.date);
    manualEditLinkEl.href = `edit_plan.html?${qs.toString()}`;
  }

  function renderFullProposal(trip) {
    currentTrip = trip;
    setProposalSectionsVisible(true);
    const isOwner = canManageTrip(trip);
    const editable = isTripStatusEditable(trip);
    if (btnOpenReplan) {
      btnOpenReplan.style.display = isOwner && String(trip?.status || 'DRAFT').toUpperCase() === 'DRAFT' ? '' : 'none';
    }
    if (btnApplyProposal) {
      btnApplyProposal.style.display = isOwner && String(trip?.status || 'DRAFT').toUpperCase() === 'DRAFT' && editable ? '' : 'none';
    }
    renderOverview(trip);
    renderTripLogisticsCard(logisticsSection, trip);
    renderWarnings(trip);
    renderDayTabs(trip);
    syncProposalManualEditLink(trip);
    renderDayTimeline(trip, activeDayNumber);
    renderBudget(trip);
    renderChecklist(trip);
  }

  btnOpenReplan?.addEventListener('click', openReplanModal);
  btnCloseReplan?.addEventListener('click', closeReplanModal);
  btnCancelReplan?.addEventListener('click', closeReplanModal);
  replanModal?.addEventListener('click', (e) => {
    if (e.target === replanModal) closeReplanModal();
  });

  replanTextarea?.addEventListener('input', () => {
    if (replanErrorEl) {
      replanErrorEl.textContent = '';
      replanErrorEl.style.display = 'none';
    }
  });

  btnSubmitReplan?.addEventListener('click', async () => {
    if (isBusy || !currentTrip) return;

    const reasons = Array.from(selectedReasons);
    const customFeedback = replanTextarea ? replanTextarea.value.trim() : '';

    if (reasons.length === 0 && !customFeedback) {
      if (replanErrorEl) {
        replanErrorEl.textContent = 'Vui lòng chọn ít nhất 1 lý do hoặc nhập phản hồi để AI điều chỉnh chính xác hơn.';
        replanErrorEl.style.display = 'block';
      }
      return;
    }

    closeReplanModal();
    setLoading(true, 'AI đang thiết kế phương án mới phù hợp hơn với bạn...');

    try {
      const updatedTrip = await tripsService.replanTripWithFeedback(currentTrip.trip_id, {
        selected_reasons: reasons,
        custom_feedback: customFeedback
      });
      activeDayNumber = 1;
      renderFullProposal(updatedTrip);
      const fallbackNotice = getFallbackInfoNotice(updatedTrip);
      if (fallbackNotice) {
        showToast(fallbackNotice, 'info');
      } else {
        const summaryNote = updatedTrip.replan_summary ? ` ${updatedTrip.replan_summary}` : '';
        showToast(`Đã cập nhật phương án lịch trình mới phù hợp hơn với bạn!${summaryNote}`, 'success');
      }
      document.querySelector('.proposal-scroll-content')?.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      showToast(err?.message || 'Không thể tái lập lịch trình lúc này. Vui lòng thử lại.', 'error');
    } finally {
      setLoading(false);
    }
  });

  // ---------------------------------------------------------------------------
  // 7. Apply Proposal CTA (POST /api/v1/trips/{trip_id}/apply)
  // ---------------------------------------------------------------------------
  btnApplyProposal?.addEventListener('click', async (e) => {
    e.preventDefault();
    if (isBusy || !currentTrip) return;

    const applyLabel = btnApplyProposal.querySelector('span');
    const prevLabel = applyLabel ? applyLabel.textContent : 'Áp dụng lịch trình';
    if (applyLabel) applyLabel.textContent = 'Đang áp dụng...';
    btnApplyProposal.setAttribute('aria-disabled', 'true');
    setLoading(true, 'Đang lưu và kích hoạt lịch trình chính thức...');

    try {
      const activeTrip = await tripsService.applyTripPlan(currentTrip.trip_id);
      sessionStorage.setItem('activeTripProposalApplied', 'true');
      window.location.href = `./itinerary.html?trip_id=${encodeURIComponent(activeTrip.trip_id)}`;
    } catch (err) {
      setLoading(false);
      btnApplyProposal.removeAttribute('aria-disabled');
      if (applyLabel) applyLabel.textContent = prevLabel;
      showToast(err?.message || 'Không thể áp dụng lịch trình lúc này. Dữ liệu bản nháp vẫn được giữ nguyên.', 'error');
    }
  });

  // ---------------------------------------------------------------------------
  // 8. Bootstrap Data Load (Skeleton + Error/Retry State)
  // ---------------------------------------------------------------------------
  async function loadProposal() {
    if (timelineWrap) {
      renderLoadingState(timelineWrap, { message: 'Đang tải đề xuất lịch trình AI...', variant: 'skeleton', count: 3 });
    }
    try {
      const params = new URLSearchParams(window.location.search);
      const tripId = (params.get('trip_id') || '').trim();
      const requestedDay = parseInt(params.get('day') || '', 10);
      const { trip, isDemoFallback } = await tripsService.getTripDetail(tripId, { preferDraft: true });
      if (!trip) {
        setProposalSectionsVisible(false);
        if (pageTitleEl) pageTitleEl.textContent = 'Chưa có bản đề xuất';
        if (metaSubtitleEl) metaSubtitleEl.textContent = 'Hãy tạo kế hoạch chuyến đi mới để xem đề xuất.';
        renderEmptyState(timelineWrap, {
          title: 'Chưa có bản đề xuất nào',
          description: 'Hãy nhập thông tin chuyến đi để AI xây dựng lịch trình tối ưu cho bạn.',
          icon: 'compass',
          actionLabel: 'Tạo chuyến đi mới',
          onAction: () => {
            window.location.href = './plan.html';
          }
        });
        return;
      }
      if (Number.isInteger(requestedDay) && (trip.days || []).some((d) => Number(d.day_number) === requestedDay)) {
        activeDayNumber = requestedDay;
      }
      renderFullProposal(trip);
      const savedId = params.get('saved_place');
      const savedAction = params.get('saved_action') || 'add';
      const activeDayObj = (trip.days || []).find((d) => Number(d.day_number) === Number(activeDayNumber));
      const savedItem = savedId ? activeDayObj?.items?.find((it) => it.place_id === savedId) : null;
      if (savedId && savedItem) {
        const verb =
          savedAction === 'replace'
            ? `Đã thay bằng ${savedItem.place_name} tại`
            : `Đã thêm ${savedItem.place_name} vào`;
        showToast(`${verb} ngày ${activeDayNumber}, từ ${savedItem.start_time} đến ${savedItem.end_time}.`, 'success');
        params.delete('saved_place');
        params.delete('saved_action');
        try {
          window.history.replaceState(null, '', `?${params.toString()}`);
        } catch {}
      } else if (params.get('edited') === '1') {
        showToast(`Đã lưu chỉnh sửa lịch trình ngày ${activeDayNumber}.`, 'success');
        params.delete('edited');
        try {
          window.history.replaceState(null, '', `?${params.toString()}`);
        } catch {}
      } else if (isDemoFallback) {
        showToast('Đang hiển thị bản đề xuất mẫu Đà Lạt 3N2Đ (Chế độ xem trước Demo).', 'info');
      } else {
        const fallbackNotice = getFallbackInfoNotice(trip);
        if (fallbackNotice) {
          showToast(fallbackNotice, 'info');
        }
      }
    } catch (err) {
      const msg = err?.message || 'Không thể tải dữ liệu đề xuất lịch trình. Vui lòng thử lại.';
      setProposalSectionsVisible(false);
      if (pageTitleEl) pageTitleEl.textContent = 'Không thể tải bản đề xuất';
      if (metaSubtitleEl) metaSubtitleEl.textContent = 'Vui lòng kiểm tra kết nối máy chủ và thử lại.';
      showToast(msg, 'error');
      renderErrorState(timelineWrap, {
        title: 'Không thể tải bản đề xuất',
        message: msg,
        onRetry: loadProposal
      });
    }
  }

  loadProposal();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initProposalPage);
} else {
  initProposalPage();
}
