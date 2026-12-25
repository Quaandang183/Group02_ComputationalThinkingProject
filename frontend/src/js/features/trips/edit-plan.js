/**
 * // Đường dẫn: frontend/src/js/features/trips/edit-plan.js
 * TripWise - Manual Itinerary Editor & Smart Replan Controller (src/screens/trip/edit_plan.html)
 * Cho phép đổi thứ tự hoạt động (Lên/Xuống giữ nguyên khung bao thời gian), sửa khung giờ, xóa điểm,
 * thêm/thay thế từ Explore (suggestion.html), lưu qua PUT /api/v1/trips/{trip_id}/manual-edit,
 * và phân biệt rõ luồng AI Tinh chỉnh giữa DRAFT (tạo lại bản nháp) và ACTIVE (previewReplanStop 1 điểm).
 */

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth, escapeHtml } from '../../core/auth-storage.js';
import {
  tripsService,
  formatTripCost,
  canManageTrip,
  isTripItemProtected,
  isTripStatusEditable
} from '../../services/trips.service.js';
import { swapStopsPreservingEnvelope } from '../../services/manual-slots.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../../services/mock-data.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const WEEKDAYS_VN = [
  'Chủ Nhật',
  'Thứ Hai',
  'Thứ Ba',
  'Thứ Tư',
  'Thứ Năm',
  'Thứ Sáu',
  'Thứ Bảy'
];

function parseIsoDateLocal(dateStr) {
  if (!dateStr) return null;
  const parts = String(dateStr).trim().split('T')[0].split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return null;
  return new Date(parts[0], parts[1] - 1, parts[2]);
}

function formatDayFullLabelVN(dayObj) {
  if (!dayObj) return '';
  const d = parseIsoDateLocal(dayObj.date);
  if (d) {
    return `${WEEKDAYS_VN[d.getDay()]} - ${d.getDate()} Tháng ${d.getMonth() + 1}, ${d.getFullYear()}`;
  }
  return `Ngày ${dayObj.day_number}${dayObj.theme ? ` • ${dayObj.theme}` : ''}`;
}

function formatShortDateVN(dateStr) {
  const d = parseIsoDateLocal(dateStr);
  if (!d) return '';
  return `${d.getDate()}/${d.getMonth() + 1}`;
}

function formatVnd(amount) {
  return formatTripCost(amount);
}

function canonicalizeDaysForDirtyCheck(days = []) {
  return JSON.stringify(
    (Array.isArray(days) ? days : []).map((d, dIdx) => ({
      day_number: Number(d?.day_number) || dIdx + 1,
      items: (Array.isArray(d?.items) ? d.items : []).map((it) => ({
        item_id: String(it?.item_id || '').trim(),
        place_id: String(it?.place_id || '').trim(),
        start_time: String(it?.start_time || '').trim().slice(0, 5),
        end_time: String(it?.end_time || '').trim().slice(0, 5)
      }))
    }))
  );
}

function describeProtectionReason(item) {
  if (item?.user_checked_in || Number(item?.checked_in_count) > 0) return 'Đã check-in';
  if (item?.has_expense) return 'Đã ghi chi phí';
  const st = String(item?.status || '').toUpperCase();
  if (st && st !== 'PENDING') return 'Đã hoàn thành';
  return 'Đã khóa';
}

function initEditPlanPage() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;
  const tabSmartBtn = document.getElementById('tabSmartBtn');
  const tabManualBtn = document.getElementById('tabManualBtn');
  const smartPanel = document.getElementById('smartPanel');
  const manualPanel = document.getElementById('manualPanel');
  const btnSmartSubmit = document.getElementById('btnSmartSubmit');
  const btnManualSubmit = document.getElementById('btnManualSubmit');
  const btnBack = document.getElementById('btnBackToOrigin');
  const btnCancel = document.getElementById('btnEditCancel');
  const btnAddStop = document.getElementById('btnAddStop');
  const manualDayTabsEl = document.getElementById('manualDayTabs');
  const manualActiveDayDateEl = document.getElementById('manualActiveDayDate');
  const manualStopsListEl = document.getElementById('manualStopsList');
  const feedbackBannerEl = document.getElementById('editPlanFeedbackBanner');
  const smartRejectStopsGroup = document.getElementById('smartRejectStopsGroup');
  const smartRejectStopsList = document.getElementById('smartRejectStopsList');

  let currentTrip = null;
  let workingDays = [];
  let activeDayNumber = 1;
  let isSaving = false;
  let activePreviewBoxEl = null;
  function invalidatePreview() {
    activePreviewBoxEl?.remove();
    activePreviewBoxEl = null;
  }
  smartRejectStopsList?.addEventListener('change', invalidatePreview);
  document.getElementById('customFeedbackInput')?.addEventListener('input', invalidatePreview);
  document.querySelectorAll('.edit-category-card, .feedback-tag-pill').forEach((el) => {
    el.addEventListener('click', invalidatePreview);
  });

  const params = new URLSearchParams(window.location.search);
  const urlTripId = (params.get('trip_id') || '').trim();
  const initialTab = params.get('tab') || 'manual';
  const rawDayParam = params.get('day');
  const initialDayParam = rawDayParam !== null && rawDayParam !== '' ? Number(rawDayParam) : NaN;
  const initialDateParam = (params.get('date') || '').trim();
  const explicitReturnTo = (params.get('return_to') || '').trim();

  function resolveOriginScreen(trip = currentTrip) {
    if (explicitReturnTo === 'proposal') return 'proposal';
    if (explicitReturnTo === 'itinerary') return 'itinerary';
    if (String(trip?.status || '').toUpperCase() === 'DRAFT') return 'proposal';
    return 'itinerary';
  }

  function buildOriginUrl(extraParams = {}) {
    const screen = resolveOriginScreen();
    const page = screen === 'proposal' ? 'proposal.html' : 'itinerary.html';
    const qs = new URLSearchParams();
    if (currentTrip?.trip_id) qs.set('trip_id', currentTrip.trip_id);
    if (Number.isInteger(activeDayNumber) && activeDayNumber >= 1) {
      qs.set('day', String(activeDayNumber));
    }
    Object.entries(extraParams).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
    });
    const qStr = qs.toString();
    return `${page}${qStr ? `?${qStr}` : ''}`;
  }

  function showFeedback(message, variant = 'info') {
    if (!feedbackBannerEl) return;
    if (!message) {
      feedbackBannerEl.style.display = 'none';
      feedbackBannerEl.textContent = '';
      return;
    }
    feedbackBannerEl.textContent = message;
    feedbackBannerEl.className = `edit-feedback-banner is-${variant}`;
    feedbackBannerEl.style.display = 'block';
  }

  function hasUnsavedManualChanges() {
    if (!currentTrip) return false;
    return canonicalizeDaysForDirtyCheck(workingDays) !== canonicalizeDaysForDirtyCheck(currentTrip.days);
  }

  function setActiveTab(tab) {
    const isManual = tab === 'manual';
    tabSmartBtn?.classList.toggle('active', !isManual);
    tabSmartBtn?.setAttribute('aria-selected', !isManual ? 'true' : 'false');
    tabManualBtn?.classList.toggle('active', isManual);
    tabManualBtn?.setAttribute('aria-selected', isManual ? 'true' : 'false');

    smartPanel?.classList.toggle('active', !isManual);
    manualPanel?.classList.toggle('active', isManual);

    if (btnSmartSubmit) btnSmartSubmit.style.display = isManual ? 'none' : 'flex';
    if (btnManualSubmit) btnManualSubmit.style.display = isManual ? 'flex' : 'none';
  }

  function getActiveDayObj() {
    return workingDays.find((d) => Number(d.day_number) === Number(activeDayNumber)) || null;
  }

  function isDayTransportOnly(dayObj) {
    if (!dayObj) return false;
    return (
      String(dayObj.day_type || '').toUpperCase() === 'TRANSPORT_ONLY' ||
      (Array.isArray(currentTrip?.transport_only_days) &&
        currentTrip.transport_only_days.includes(Number(dayObj.day_number)))
    );
  }

  function syncNavigationAndUrl() {
    const activeDayObj = getActiveDayObj();
    if (manualActiveDayDateEl) {
      manualActiveDayDateEl.textContent = activeDayObj ? formatDayFullLabelVN(activeDayObj) : '';
    }
    if (currentTrip) {
      const backHref = buildOriginUrl();
      if (btnBack) btnBack.href = backHref;
      if (btnCancel) btnCancel.href = backHref;
      if (btnAddStop) {
        const editable = isTripStatusEditable(currentTrip) && Boolean(activeDayObj) && !isDayTransportOnly(activeDayObj);
        btnAddStop.disabled = !editable;
      }
      try {
        const nextUrl = new URL(window.location.href);
        nextUrl.searchParams.set('trip_id', currentTrip.trip_id);
        nextUrl.searchParams.set('day', String(activeDayNumber));
        if (activeDayObj?.date) nextUrl.searchParams.set('date', activeDayObj.date);
        window.history.replaceState(null, '', nextUrl.toString());
      } catch {
        // Ignore history errors
      }
    }
  }

  function renderDayTabs() {
    syncNavigationAndUrl();
    if (!manualDayTabsEl) return;
    manualDayTabsEl.innerHTML = workingDays
      .map((d) => {
        const isActive = Number(d.day_number) === Number(activeDayNumber);
        const shortDate = formatShortDateVN(d.date);
        return `
          <button type="button" class="manual-day-pill ${isActive ? 'active' : ''}" data-day-num="${d.day_number}" aria-pressed="${isActive ? 'true' : 'false'}">
            Ngày ${d.day_number}${shortDate ? ` · ${shortDate}` : ''} (${(d.items || []).length})
          </button>
        `;
      })
      .join('');

    manualDayTabsEl.querySelectorAll('.manual-day-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeDayNumber = Number(btn.dataset.dayNum) || 1;
        renderDayTabs();
        renderManualStops();
      });
    });
  }

  async function flushPendingChangesAndNavigateToExplore({ replaceItemId = '' } = {}) {
    if (!currentTrip || isSaving) return;
    if (!isTripStatusEditable(currentTrip)) {
      const msg = 'Chuyến đi đã kết thúc, không thể chỉnh sửa.';
      showFeedback(msg, 'error');
      showToast(msg, 'error');
      return;
    }
    const dayObj = getActiveDayObj();
    if (!dayObj) {
      const msg = 'Ngày đã chọn không tồn tại trong lịch trình. Vui lòng chọn một ngày hợp lệ.';
      showFeedback(msg, 'error');
      showToast(msg, 'error');
      return;
    }
    if (isDayTransportOnly(dayObj)) {
      const msg = `Ngày ${activeDayNumber} chỉ dành cho di chuyển cố định, không có khung giờ thêm địa điểm.`;
      showFeedback(msg, 'error');
      showToast(msg, 'error');
      return;
    }

    if (hasUnsavedManualChanges()) {
      isSaving = true;
      setButtonLoading(btnManualSubmit, true, 'Đang lưu tạm trước khi mở Khám phá...');
      showFeedback('Đang lưu các thay đổi hiện tại lên máy chủ trước khi chọn địa điểm…', 'info');
      try {
        const res = await tripsService.updateTripManualEdit(currentTrip.trip_id, workingDays, {
          expected_revision: currentTrip.revision
        });
        if (!res?.saved || !res?.updated_trip) {
          throw new Error('Chưa xác nhận được lưu lịch trình hiện tại.');
        }
        currentTrip = res.updated_trip;
        workingDays = JSON.parse(JSON.stringify(currentTrip.days || []));
      } catch (err) {
        const msg =
          err?.issues?.[0] ||
          err?.message ||
          'Không thể lưu thay đổi hiện tại. Dữ liệu bạn đang sửa vẫn được giữ nguyên — hãy điều chỉnh rồi thử lại.';
        showFeedback(msg, 'error');
        showToast(msg, 'error', 3800);
        return;
      } finally {
        isSaving = false;
        setButtonLoading(btnManualSubmit, false);
      }
    }

    const qs = new URLSearchParams({
      trip_id: currentTrip.trip_id,
      day: String(activeDayNumber),
      return_to: 'edit_plan',
      origin: resolveOriginScreen()
    });
    if (dayObj?.date) qs.set('date', dayObj.date);
    if (replaceItemId) {
      qs.set('replace_item_id', replaceItemId);
    } else {
      qs.set('mode', 'add');
    }
    window.location.href = `suggestion.html?${qs.toString()}`;
  }

  function renderManualStops() {
    if (!manualStopsListEl) return;
    const dayObj = getActiveDayObj();
    if (!dayObj) {
      renderEmptyState(manualStopsListEl, {
        title: 'Ngày được chọn không hợp lệ',
        description: 'Vui lòng chọn một ngày có trong thanh ngày của chuyến đi ở phía trên.',
        icon: 'compass',
        compact: true
      });
      return;
    }

    const items = Array.isArray(dayObj.items) ? dayObj.items : [];
    const tripEditable = isTripStatusEditable(currentTrip);
    const transportOnly = isDayTransportOnly(dayObj);

    if (items.length === 0) {
      renderEmptyState(manualStopsListEl, {
        title: transportOnly
          ? `Ngày ${activeDayNumber} là ngày di chuyển cố định`
          : `Ngày ${activeDayNumber} chưa có hoạt động`,
        description: transportOnly
          ? 'Ngày này dành trọn cho lịch di chuyển cố định của chuyến đi, không xếp điểm tham quan.'
          : 'Thêm địa điểm văn hóa, ẩm thực hoặc cà phê chill từ Khám phá để hoàn thiện ngày này.',
        icon: 'mapPin',
        actionLabel: tripEditable && !transportOnly ? '+ Thêm từ Explore' : '',
        onAction:
          tripEditable && !transportOnly
            ? () => {
                flushPendingChangesAndNavigateToExplore();
              }
            : null,
        compact: true
      });
      return;
    }

    clearLoadingState(manualStopsListEl);

    manualStopsListEl.innerHTML = items
      .map((item, idx) => {
        const locked = !tripEditable || isTripItemProtected(item);
        const lockLabel = !tripEditable ? 'Đã kết thúc' : locked ? describeProtectionReason(item) : '';
        const prevLocked = idx > 0 && isTripItemProtected(items[idx - 1]);
        const nextLocked = idx < items.length - 1 && isTripItemProtected(items[idx + 1]);
        const disableUp = idx === 0 || locked || prevLocked;
        const disableDown = idx === items.length - 1 || locked || nextLocked;

        return `
          <article class="manual-stop-card manual-stop-card-v3 ${locked ? 'is-locked-stop' : ''}" data-item-id="${escapeHtml(item.item_id)}" data-idx="${idx}">
            <div class="manual-stop-order-badge">${idx + 1}</div>
            <div class="manual-stop-info">
              <div class="manual-time-inputs">
                <input type="time" class="manual-time-field" data-time-field="start_time" data-idx="${idx}" value="${escapeHtml(item.start_time || '09:00')}" aria-label="Giờ bắt đầu" ${locked ? 'disabled' : ''}>
                <span class="manual-time-dash">–</span>
                <input type="time" class="manual-time-field" data-time-field="end_time" data-idx="${idx}" value="${escapeHtml(item.end_time || '11:00')}" aria-label="Giờ kết thúc" ${locked ? 'disabled' : ''}>
              </div>
              <div class="manual-stop-name">
                ${escapeHtml(item.place_name)}
                ${lockLabel ? `<span style="display:inline-block;margin-left:6px;padding:1px 7px;border-radius:999px;font-size:11px;background:#fef0e8;color:#ad4016;font-weight:600;">${escapeHtml(lockLabel)}</span>` : ''}
              </div>
              <div class="manual-stop-sub">${escapeHtml(formatVnd(item.estimated_cost))}${item.address ? ` · ${escapeHtml(item.address)}` : ''}</div>
            </div>
            <div class="manual-stop-actions-v3">
              <button type="button" class="btn-manual-move" data-move-dir="up" data-idx="${idx}" ${disableUp ? 'disabled' : ''} title="${disableUp && idx > 0 ? 'Không thể đổi thứ tự điểm đã khóa' : 'Chuyển lên'}" aria-label="Chuyển lên">▲</button>
              <button type="button" class="btn-manual-move" data-move-dir="down" data-idx="${idx}" ${disableDown ? 'disabled' : ''} title="${disableDown && idx < items.length - 1 ? 'Không thể đổi thứ tự điểm đã khóa' : 'Chuyển xuống'}" aria-label="Chuyển xuống">▼</button>
              <button type="button" class="btn-manual-replace" data-replace-id="${escapeHtml(item.item_id)}" ${locked ? 'disabled' : ''} title="${locked ? `Không thể thay thế (${lockLabel})` : 'Thay thế từ Explore'}" aria-label="Thay thế địa điểm">⇄</button>
              <button type="button" class="btn-stop-delete" data-delete-idx="${idx}" ${locked ? 'disabled' : ''} title="${locked ? `Không thể xóa (${lockLabel})` : 'Xóa điểm này'}" aria-label="Xóa điểm đến">✕</button>
            </div>
          </article>
        `;
      })
      .join('');

    manualStopsListEl.querySelectorAll('.manual-time-field').forEach((input) => {
      input.addEventListener('change', () => {
        const idx = Number(input.dataset.idx);
        const field = input.dataset.timeField;
        const target = dayObj.items[idx];
        if (!target || !field || isTripItemProtected(target)) return;
        target[field] = input.value;
        showFeedback('');
      });
    });

    manualStopsListEl.querySelectorAll('.btn-manual-move').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.dataset.idx);
        const dir = btn.dataset.moveDir;
        const targetIdx = dir === 'up' ? idx - 1 : idx + 1;
        if (targetIdx < 0 || targetIdx >= dayObj.items.length) return;
        if (isTripItemProtected(dayObj.items[idx]) || isTripItemProtected(dayObj.items[targetIdx])) {
          showFeedback('Không thể đổi thứ tự điểm đã check-in, đã hoàn thành hoặc đã ghi nhận chi phí.', 'error');
          return;
        }
        const movedName = dayObj.items[idx]?.place_name || 'Địa điểm';
        dayObj.items = swapStopsPreservingEnvelope(dayObj.items, idx, targetIdx);
        renderManualStops();
        showFeedback(`Đã chuyển "${movedName}" ${dir === 'up' ? 'lên trên' : 'xuống dưới'} và đồng bộ khung giờ. Bấm "Lưu thay đổi" để áp dụng.`, 'info');
      });
    });

    manualStopsListEl.querySelectorAll('.btn-manual-replace').forEach((btn) => {
      btn.addEventListener('click', () => {
        const replaceId = btn.dataset.replaceId;
        const target = dayObj.items.find((it) => it.item_id === replaceId);
        if (target && isTripItemProtected(target)) {
          showFeedback('Không thể thay thế điểm đã check-in, đã hoàn thành hoặc đã ghi nhận chi phí.', 'error');
          return;
        }
        flushPendingChangesAndNavigateToExplore({ replaceItemId: replaceId });
      });
    });

    manualStopsListEl.querySelectorAll('.btn-stop-delete').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.dataset.deleteIdx);
        const target = dayObj.items[idx];
        if (target && isTripItemProtected(target)) {
          showFeedback('Không thể xóa điểm đã check-in, đã hoàn thành hoặc đã ghi nhận chi phí.', 'error');
          return;
        }
        const removed = dayObj.items.splice(idx, 1)[0];
        renderDayTabs();
        renderManualStops();
        if (removed) {
          showFeedback(`Đã xóa "${removed.place_name}" khỏi Ngày ${activeDayNumber}. Bấm "Lưu thay đổi" để cập nhật.`, 'info');
        }
      });
    });
  }

  document.querySelectorAll('.edit-category-card').forEach((card) => {
    card.addEventListener('click', () => {
      const sel = card.classList.toggle('selected');
      card.setAttribute('aria-checked', sel ? 'true' : 'false');
    });
  });

  document.querySelectorAll('.feedback-tag-pill').forEach((pill) => {
    pill.addEventListener('click', () => {
      const active = pill.classList.toggle('active');
      pill.setAttribute('aria-pressed', active ? 'true' : 'false');
      const raw = pill.dataset.tag || pill.textContent.replace(/^✓\s*/, '');
      pill.textContent = active ? `✓ ${raw}` : raw;
    });
  });

  tabSmartBtn?.addEventListener('click', () => setActiveTab('smart'));
  tabManualBtn?.addEventListener('click', () => setActiveTab('manual'));

  const btnFeedbackMic = document.getElementById('btnFeedbackMic');
  if (btnFeedbackMic) {
    btnFeedbackMic.addEventListener('click', () => {
      const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SpeechRec) {
        showToast('Trình duyệt hiện tại chưa hỗ trợ nhập giọng nói. Vui lòng nhập trực tiếp.', 'info', 2600);
        document.getElementById('customFeedbackInput')?.focus();
        return;
      }
      const rec = new SpeechRec();
      rec.lang = 'vi-VN';
      rec.onresult = (e) => {
        const transcript = e?.results?.[0]?.[0]?.transcript || '';
        const ta = document.getElementById('customFeedbackInput');
        if (ta && transcript) {
          invalidatePreview();
          ta.value = ta.value ? `${ta.value.trim()} ${transcript}` : transcript;
        }
      };
      rec.onerror = () => showToast('Không thể thu âm lúc này. Vui lòng nhập văn bản.', 'info', 2500);
      try { rec.start(); showToast('Đang nghe phản hồi của bạn...', 'info', 2000); } catch {}
    });
  }

  btnAddStop?.addEventListener('click', () => {
    flushPendingChangesAndNavigateToExplore();
  });

  // Save Manual Edit -> PUT /api/v1/trips/{trip_id}/manual-edit -> origin screen
  btnManualSubmit?.addEventListener('click', async () => {
    if (isSaving || !currentTrip) return;
    if (!isTripStatusEditable(currentTrip)) {
      showFeedback('Chuyến đi đã kết thúc, không thể lưu thay đổi.', 'error');
      return;
    }
    if (!hasUnsavedManualChanges()) {
      window.location.href = buildOriginUrl();
      return;
    }
    isSaving = true;
    setButtonLoading(btnManualSubmit, true, 'Đang lưu lịch trình...');
    showFeedback('');

    try {
      const res = await tripsService.updateTripManualEdit(currentTrip.trip_id, workingDays, {
        expected_revision: currentTrip.revision
      });
      if (res?.updated_trip) {
        currentTrip = res.updated_trip;
        workingDays = JSON.parse(JSON.stringify(currentTrip.days || []));
      }
      window.location.href = buildOriginUrl({ edited: 1 });
    } catch (err) {
      isSaving = false;
      setButtonLoading(btnManualSubmit, false);
      const isConflict = err?.status === 409 && err?.code === 'CONCURRENT_MODIFICATION';
      const detailIssue = err?.issues?.[0];
      const msg = isConflict
        ? `${err.message || 'Lịch trình vừa được cập nhật từ thao tác khác.'} Vui lòng tải lại trang để xem phiên bản mới nhất trước khi lưu.`
        : detailIssue || err?.message || 'Không thể lưu thay đổi lúc này. Vui lòng thử lại.';
      showFeedback(msg, 'error');
      showToast(msg, 'error', isConflict ? 4500 : 3400);
    }
  });

  function renderSmartRejectStops() {
    if (!smartRejectStopsGroup || !smartRejectStopsList || !currentTrip) return;
    const isActiveTrip = String(currentTrip.status || '').toUpperCase() === 'ACTIVE';
    const isOwner = canManageTrip(currentTrip);
    const labelEl = smartRejectStopsGroup.querySelector('.feedback-group-label');
    const smartSubmitSpan = btnSmartSubmit?.querySelector('span');

    if (isActiveTrip) {
      if (labelEl) {
        labelEl.textContent = 'Bạn muốn đổi điểm nào?';
      }
      if (smartSubmitSpan) {
        smartSubmitSpan.textContent = 'Xem phương án đổi điểm';
      }
      if (btnSmartSubmit) {
        btnSmartSubmit.disabled = !isTripStatusEditable(currentTrip);
      }
    } else {
      if (labelEl) {
        labelEl.textContent = 'Chọn điểm cụ thể muốn AI thay thế (tùy chọn)';
      }
      if (smartSubmitSpan) {
        smartSubmitSpan.textContent = 'Tạo lại kế hoạch mới';
      }
      if (btnSmartSubmit) {
        btnSmartSubmit.disabled = !isOwner || !isTripStatusEditable(currentTrip);
      }
    }

    const allStops = [];
    workingDays.forEach((d, dIdx) => {
      (d.items || []).forEach((it, sIdx) => {
        if (it?.item_id || it?.place_id) {
          allStops.push({
            item_id: it.item_id || '',
            place_id: it.place_id || '',
            day_number: d.day_number || dIdx + 1,
            stop_index: sIdx,
            place_name: it.place_name || 'Địa điểm',
            time: `${it.start_time || ''} - ${it.end_time || ''}`.trim(),
            locked: isTripItemProtected(it),
            lockReason: isTripItemProtected(it) ? describeProtectionReason(it) : ''
          });
        }
      });
    });

    if (allStops.length === 0) {
      smartRejectStopsGroup.style.display = 'none';
      smartRejectStopsList.innerHTML = '';
      return;
    }

    const preselectedItemId = params.get('item_id') || '';
    const firstUnlocked =
      allStops.find((s) => !s.locked && (s.item_id === preselectedItemId || Number(s.day_number) === Number(activeDayNumber))) ||
      allStops.find((s) => !s.locked);

    smartRejectStopsGroup.style.display = 'block';
    const inputType = isActiveTrip ? 'radio' : 'checkbox';
    smartRejectStopsList.innerHTML = allStops
      .map((s) => {
        const checked = isActiveTrip && firstUnlocked && s.item_id === firstUnlocked.item_id && s.day_number === firstUnlocked.day_number;
        return `
          <label class="edit-reject-stop-row ${s.locked ? 'is-disabled' : ''}" style="${s.locked ? 'opacity:0.6;' : ''}">
            <input
              type="${inputType}"
              name="smartRejectStopChoice"
              class="smart-reject-stop-cb"
              value="${escapeHtml(s.item_id)}"
              data-day-number="${escapeHtml(s.day_number)}"
              data-stop-index="${escapeHtml(s.stop_index)}"
              data-place-id="${escapeHtml(s.place_id)}"
              ${checked ? 'checked' : ''}
              ${s.locked ? 'disabled' : ''}
            >
            <span>
              <strong>Ngày ${escapeHtml(s.day_number)}</strong> (${escapeHtml(s.time)}) · ${escapeHtml(s.place_name)}
              ${s.locked ? `<em>(${escapeHtml(s.lockReason)})</em>` : ''}
            </span>
          </label>
        `;
      })
      .join('');
  }

  function ensureActivePreviewBox() {
    if (activePreviewBoxEl && activePreviewBoxEl.isConnected) return activePreviewBoxEl;
    activePreviewBoxEl = document.createElement('div');
    activePreviewBoxEl.id = 'activeStopPreviewBox';
    activePreviewBoxEl.style.cssText =
      'margin-top:14px;padding:14px;border-radius:16px;border:1px solid #efdfcf;background:#fffaf5;color:#162844;';
    smartPanel?.appendChild(activePreviewBoxEl);
    return activePreviewBoxEl;
  }

  async function handleActiveTripStopPreview({ selectedReasons, customFeedback }) {
    if (hasUnsavedManualChanges()) {
      showToast('Hãy lưu thay đổi thủ công trước khi đề xuất điểm mới.', 'info');
      return;
    }
    const chosenInput = document.querySelector('.smart-reject-stop-cb:checked');
    if (!chosenInput) {
      const msg = 'Vui lòng chọn 1 điểm dừng (chưa check-in) để xem phương án thay thế cho lịch đã áp dụng.';
      showFeedback(msg, 'error');
      showToast(msg, 'info');
      return;
    }

    const targetItemId = chosenInput.value;
    const dayNumber = Number(chosenInput.dataset.dayNumber);
    const stopIndex = Number(chosenInput.dataset.stopIndex);
    const rejectedPlaceId = chosenInput.dataset.placeId;
    const reasonText =
      customFeedback.trim().slice(0, 500) || (selectedReasons || []).filter(Boolean).join('; ').slice(0, 500) ||
      'Đề xuất địa điểm thay thế phù hợp hơn';

    const sourceDays = currentTrip.days || [];
    const planPayload = {
      party_size: Math.max(1, Number(currentTrip.num_people) || 1),
      expected_revision: currentTrip.revision,
      days: sourceDays.map((d, dIdx) => ({
        day_number: Number(d.day_number) || dIdx + 1,
        stops: (d.items || []).map((it) => ({
          place_id: it.place_id,
          start_time: String(it.start_time || '09:00').slice(0, 5),
          end_time: String(it.end_time || '11:00').slice(0, 5),
          ai_reason: String(it.ai_reason || 'Điểm đến hiện tại.').slice(0, 500)
        }))
      }))
    };

    isSaving = true;
    setButtonLoading(btnSmartSubmit, true, 'Đang tìm địa điểm…');
    showFeedback('');
    const previewBox = ensureActivePreviewBox();
    previewBox.setAttribute('aria-live', 'polite');
    previewBox.hidden = true;
    previewBox.replaceChildren();

    try {
      const preview = await tripsService.previewReplanStop(currentTrip.trip_id, {
        plan: planPayload,
        day_number: dayNumber,
        stop_index: stopIndex,
        rejected_place_id: rejectedPlaceId,
        feedback_reason: reasonText
      });

      if (activePreviewBoxEl !== previewBox) return;
      previewBox.hidden = false;
      const originalStop = sourceDays.find((d) => Number(d.day_number) === dayNumber)?.items?.[stopIndex];
      const replacementMeta = preview?.replacement_place;
      if (!preview?.replacement_place_id || preview.status === 'no_replacement' ||
          replacementMeta?.place_id !== preview.replacement_place_id ||
          !replacementMeta?.place_name?.trim() || replacementMeta.place_id === rejectedPlaceId ||
          originalStop?.item_id !== targetItemId || originalStop?.place_id !== rejectedPlaceId) {
        previewBox.textContent = 'Chưa tìm được địa điểm phù hợp cho khung giờ này.';
        return;
      }

      const cost = replacementMeta.estimated_cost;
      const details = [
        replacementMeta.is_indoor === true ? 'Trong nhà' : '',
        Number.isFinite(cost) && cost >= 0 ? `${preview.budget_certain === false ? 'Dự kiến ' : ''}${formatVnd(cost)}` : ''
      ].filter(Boolean).join(' · ');
      previewBox.innerHTML = `
        <div style="color:#516076;font-size:13px">Ngày ${escapeHtml(dayNumber)} · ${escapeHtml(originalStop.start_time)}–${escapeHtml(originalStop.end_time)}</div>
        <div style="margin:6px 0;overflow-wrap:anywhere">
          ${escapeHtml(originalStop.place_name)} → <strong>${escapeHtml(replacementMeta.place_name)}</strong>
        </div>
        ${details ? '<div style="font-size:13px;color:#516076">' + escapeHtml(details) + '</div>' : ''}
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
          <button type="button" id="btnConfirmPreviewReplace" style="flex:1;min-height:44px;border-radius:24px;border:0;background:#175439;color:white;font-weight:600;cursor:pointer">Áp dụng</button>
          <button type="button" id="btnDismissPreviewReplace" style="flex:1;min-height:44px;border-radius:24px;border:1px solid #d6c5b3;background:#fff;color:#162844;cursor:pointer;font-weight:600">Giữ nguyên</button>
        </div>
      `;

      previewBox.querySelector('#btnDismissPreviewReplace')?.addEventListener('click', () => {
        if (!isSaving) invalidatePreview();
      });

      previewBox.querySelector('#btnConfirmPreviewReplace')?.addEventListener('click', async (e) => {
        if (isSaving || hasUnsavedManualChanges()) {
          showToast('Hãy hoàn tất chỉnh sửa thủ công trước khi đổi điểm.', 'info');
          return;
        }
        if (currentTrip.revision !== planPayload.expected_revision || !chosenInput.checked) {
          invalidatePreview();
          showToast('Lịch đã thay đổi, hãy xem trước lại.', 'info');
          return;
        }
        isSaving = true;
        const confirmBtn = e.currentTarget;
        const keepBtn = previewBox.querySelector('#btnDismissPreviewReplace');
        keepBtn.disabled = true;
        confirmBtn.disabled = true;
        confirmBtn.textContent = 'Đang lưu thay đổi...';
        try {
          const applied = await tripsService.applyPlaceToTripDay(
            currentTrip.trip_id,
            dayNumber,
            replacementMeta,
            targetItemId,
            currentTrip.revision
          );
          if (!applied?.saved) throw new Error('Chưa xác nhận được thay đổi từ máy chủ.');
          if (applied.updated_trip) currentTrip = applied.updated_trip;
          window.location.href = `itinerary.html?trip_id=${encodeURIComponent(currentTrip.trip_id)}&day=${encodeURIComponent(dayNumber)}&saved_place=${encodeURIComponent(replacementMeta.place_id)}&saved_action=replace`;
        } catch (applyErr) {
          isSaving = false;
          keepBtn.disabled = false;
          confirmBtn.disabled = false;
          confirmBtn.textContent = 'Áp dụng';
          const msg = applyErr?.status === 409
            ? 'Lịch đã thay đổi. Hãy tải lại để xem lịch mới.'
            : 'Chưa xác nhận được thay đổi. Hãy tải lại lịch trước khi thử lại.';
          invalidatePreview();
          showToast(msg, 'error');
        }
      });
    } catch {
      if (activePreviewBoxEl !== previewBox) return;
      previewBox.hidden = false;
      previewBox.textContent = 'Chưa thể tìm địa điểm lúc này. Bạn thử lại sau nhé.';
    } finally {
      isSaving = false;
      setButtonLoading(btnSmartSubmit, false);
    }
  }

  // Smart Replan Submit:
  // - DRAFT -> replanTripWithFeedback() -> proposal.html
  // - ACTIVE -> previewReplanStop() read-only -> explicit user confirmation
  btnSmartSubmit?.addEventListener('click', async () => {
    if (isSaving || !currentTrip) return;
    if (!isTripStatusEditable(currentTrip)) {
      showFeedback('Chuyến đi đã kết thúc, không thể tinh chỉnh.', 'error');
      return;
    }

    const selectedCategories = Array.from(document.querySelectorAll('.edit-category-card.selected'))
      .map((c) => c.dataset.cat)
      .filter(Boolean);
    const selectedTags = Array.from(document.querySelectorAll('.feedback-tag-pill.active')).map(
      (p) => p.dataset.tag || p.textContent.replace(/^✓\s*/, '').trim()
    );
    const customFeedback = document.getElementById('customFeedbackInput')?.value?.trim() || '';

    if (String(currentTrip.status || '').toUpperCase() === 'ACTIVE') {
      await handleActiveTripStopPreview({
        selectedReasons: [...selectedTags, ...selectedCategories],
        customFeedback
      });
      return;
    }

    if (!canManageTrip(currentTrip)) {
      const msg = 'Chỉ chủ chuyến đi (OWNER) mới được phép tạo lại toàn bộ lịch trình nháp.';
      showFeedback(msg, 'error');
      showToast(msg, 'error');
      return;
    }

    const rejectedItemIds = Array.from(document.querySelectorAll('.smart-reject-stop-cb:checked'))
      .map((cb) => cb.value)
      .filter(Boolean);

    isSaving = true;
    setButtonLoading(btnSmartSubmit, true, 'AI đang tạo lại kế hoạch...');
    showFeedback('');

    try {
      const updated = await tripsService.replanTripWithFeedback(currentTrip.trip_id, {
        category: selectedCategories[0] || '',
        categories: selectedCategories,
        selected_reasons: selectedTags,
        custom_feedback: customFeedback,
        rejected_item_ids: rejectedItemIds
      });
      window.location.href = `proposal.html?trip_id=${encodeURIComponent(updated.trip_id)}`;
    } catch (err) {
      isSaving = false;
      setButtonLoading(btnSmartSubmit, false);
      const msg = err?.message || 'Không thể tạo lại kế hoạch lúc này.';
      showFeedback(msg, 'error');
      showToast(msg, 'error');
    }
  });

  async function loadEditPlanTrip() {
    if (manualStopsListEl) {
      renderLoadingState(manualStopsListEl, { message: 'Đang tải danh sách điểm dừng...', variant: 'skeleton', count: 3 });
    }
    if (btnManualSubmit) btnManualSubmit.disabled = true;
    if (btnSmartSubmit) btnSmartSubmit.disabled = true;
    if (btnAddStop) btnAddStop.disabled = true;

    try {
      const preferDraft = explicitReturnTo === 'proposal';
      const { trip } = await tripsService.getActiveTripOrById(urlTripId, { preferDraft });
      currentTrip = trip || (!urlTripId && isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);

      if (!currentTrip) {
        renderEmptyState(manualStopsListEl, {
          title: 'Chưa có chuyến đi để chỉnh sửa',
          description: 'Bạn chưa có lịch trình nào. Hãy tạo chuyến đi mới trước khi chỉnh sửa.',
          icon: 'compass',
          actionLabel: 'Tạo chuyến đi mới',
          onAction: () => {
            window.location.href = './plan.html';
          },
          compact: true
        });
        return;
      }

      const editable = isTripStatusEditable(currentTrip);
      if (btnManualSubmit) btnManualSubmit.disabled = !editable;
      if (btnSmartSubmit) btnSmartSubmit.disabled = !editable;

      workingDays = JSON.parse(JSON.stringify(currentTrip.days || []));
      const matchedByDate = initialDateParam
        ? workingDays.find((d) => String(d.date || '').trim() === initialDateParam)
        : null;
      const hasExplicitDayParam = rawDayParam !== null && rawDayParam !== '';
      const matchedByNum =
        hasExplicitDayParam && Number.isInteger(initialDayParam) && initialDayParam >= 1
          ? workingDays.find((d) => Number(d.day_number) === initialDayParam)
          : null;

      let invalidRequestedDay = false;
      if (hasExplicitDayParam && !matchedByNum && !matchedByDate) {
        invalidRequestedDay = true;
      }

      activeDayNumber = Number(
        matchedByDate?.day_number || matchedByNum?.day_number || workingDays[0]?.day_number || 1
      );

      setActiveTab(initialTab);
      renderDayTabs();
      renderManualStops();
      renderSmartRejectStops();

      if (!editable) {
        showFeedback('Chuyến đi này đã kết thúc nên chỉ có thể xem, không thể chỉnh sửa thêm.', 'info');
      } else if (invalidRequestedDay) {
        showFeedback(
          `Ngày "${rawDayParam}" không tồn tại trong chuyến đi này. Hệ thống đang hiển thị Ngày ${activeDayNumber} — vui lòng kiểm tra lại ngày trước khi chỉnh sửa.`,
          'error'
        );
      } else {
        const savedId = params.get('saved_place');
        const savedAction = params.get('saved_action') || 'add';
        const savedItem = getActiveDayObj()?.items?.find((x) => x.place_id === savedId);
        if (savedId && savedItem) {
          const verb = savedAction === 'replace' ? `Đã thay bằng ${savedItem.place_name} tại` : `Đã thêm ${savedItem.place_name} vào`;
          showFeedback(
            `${verb} ngày ${activeDayNumber}, từ ${savedItem.start_time} đến ${savedItem.end_time}.`,
            'success'
          );
          params.delete('saved_place');
          params.delete('saved_action');
          try {
            window.history.replaceState(null, '', `?${params.toString()}`);
          } catch {}
        } else if (savedId) {
          showFeedback('Chưa thấy địa điểm trong lịch đã tải lại. Hãy kiểm tra phiên bản mới nhất.', 'error');
        }
      }
    } catch (err) {
      currentTrip = null;
      workingDays = [];
      const msg = err?.message || 'Không thể tải dữ liệu chuyến đi. Vui lòng thử lại.';
      showFeedback(msg, 'error');
      renderErrorState(manualStopsListEl, {
        title: 'Không thể tải lịch trình',
        message: msg,
        onRetry: loadEditPlanTrip
      });
    }
  }

  loadEditPlanTrip();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initEditPlanPage);
} else {
  initEditPlanPage();
}
