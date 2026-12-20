/**
 * // Đường dẫn: frontend/src/js/features/trips/edit-plan.js
 * TripWise - Manual Itinerary Editor & Smart Replan Controller (src/screens/trip/edit_plan.html)
 * Cho phép đổi thứ tự hoạt động (Lên/Xuống), sửa khung giờ, xóa điểm, thêm/thay thế từ Explore (suggestion.html)
 * và lưu qua PUT /api/v1/trips/{trip_id}/manual-edit.
 */

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth, escapeHtml } from '../../core/auth-storage.js';
import { tripsService, formatTripCost } from '../../services/trips.service.js';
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

  const params = new URLSearchParams(window.location.search);
  const urlTripId = params.get('trip_id') || '';
  const initialTab = params.get('tab') || 'manual';
  const initialDayParam = parseInt(params.get('day') || '', 10);
  const initialDateParam = (params.get('date') || '').trim();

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
    return workingDays.find((d) => Number(d.day_number) === Number(activeDayNumber)) || workingDays[0];
  }

  function updateActiveDayDateHeader() {
    const activeDayObj = getActiveDayObj();
    if (manualActiveDayDateEl) {
      manualActiveDayDateEl.textContent = activeDayObj ? formatDayFullLabelVN(activeDayObj) : '';
    }
    if (btnBack && currentTrip) {
      btnBack.href = `itinerary.html?trip_id=${encodeURIComponent(currentTrip.trip_id)}&day=${encodeURIComponent(activeDayNumber)}`;
    }
  }

  function renderDayTabs() {
    updateActiveDayDateHeader();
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

  function renderManualStops() {
    if (!manualStopsListEl) return;
    const dayObj = getActiveDayObj();
    const items = Array.isArray(dayObj?.items) ? dayObj.items : [];

    if (items.length === 0) {
      renderEmptyState(manualStopsListEl, {
        title: `Ngày ${activeDayNumber} chưa có hoạt động`,
        description: 'Thêm địa điểm văn hóa, ẩm thực hoặc cà phê chill từ Khám phá để hoàn thiện ngày này.',
        icon: 'mapPin',
        actionLabel: '+ Thêm từ Explore',
        onAction: async () => {
          await saveWorkingDraftQuietly();
          const tid = encodeURIComponent(currentTrip?.trip_id || '');
          window.location.href = `suggestion.html?trip_id=${tid}&day=${activeDayNumber}&mode=add&return_to=edit_plan`;
        },
        compact: true
      });
      return;
    }

    clearLoadingState(manualStopsListEl);

    manualStopsListEl.innerHTML = items
      .map((item, idx) => {
        const isFirst = idx === 0;
        const isLast = idx === items.length - 1;
        return `
          <article class="manual-stop-card manual-stop-card-v3" data-item-id="${escapeHtml(item.item_id)}" data-idx="${idx}">
            <div class="manual-stop-order-badge">${idx + 1}</div>
            <div class="manual-stop-info">
              <div class="manual-time-inputs">
                <input type="time" class="manual-time-field" data-time-field="start_time" data-idx="${idx}" value="${escapeHtml(item.start_time || '09:00')}" aria-label="Giờ bắt đầu">
                <span class="manual-time-dash">–</span>
                <input type="time" class="manual-time-field" data-time-field="end_time" data-idx="${idx}" value="${escapeHtml(item.end_time || '11:00')}" aria-label="Giờ kết thúc">
              </div>
              <div class="manual-stop-name">${escapeHtml(item.place_name)}</div>
              <div class="manual-stop-sub">${escapeHtml(formatVnd(item.estimated_cost))}${item.address ? ` · ${escapeHtml(item.address)}` : ''}</div>
            </div>
            <div class="manual-stop-actions-v3">
              <button type="button" class="btn-manual-move" data-move-dir="up" data-idx="${idx}" ${isFirst ? 'disabled' : ''} title="Chuyển lên" aria-label="Chuyển lên">▲</button>
              <button type="button" class="btn-manual-move" data-move-dir="down" data-idx="${idx}" ${isLast ? 'disabled' : ''} title="Chuyển xuống" aria-label="Chuyển xuống">▼</button>
              <button type="button" class="btn-manual-replace" data-replace-id="${escapeHtml(item.item_id)}" title="Thay thế từ Explore" aria-label="Thay thế địa điểm">⇄</button>
              <button type="button" class="btn-stop-delete" data-delete-idx="${idx}" title="Xóa điểm này" aria-label="Xóa điểm đến">✕</button>
            </div>
          </article>
        `;
      })
      .join('');

    // Bind time edits
    manualStopsListEl.querySelectorAll('.manual-time-field').forEach((input) => {
      input.addEventListener('change', () => {
        const idx = Number(input.dataset.idx);
        const field = input.dataset.timeField;
        if (dayObj.items[idx] && field) {
          dayObj.items[idx][field] = input.value;
          showFeedback('');
        }
      });
    });

    // Bind Move Up / Move Down
    manualStopsListEl.querySelectorAll('.btn-manual-move').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.dataset.idx);
        const dir = btn.dataset.moveDir;
        const targetIdx = dir === 'up' ? idx - 1 : idx + 1;
        if (targetIdx < 0 || targetIdx >= dayObj.items.length) return;
        const temp = dayObj.items[idx];
        dayObj.items[idx] = dayObj.items[targetIdx];
        dayObj.items[targetIdx] = temp;
        renderManualStops();
        showFeedback(`Đã chuyển "${temp.place_name}" ${dir === 'up' ? 'lên trên' : 'xuống dưới'}. Bấm "Lưu thay đổi" để áp dụng.`, 'info');
      });
    });

    // Bind Replace -> navigate to suggestion.html
    manualStopsListEl.querySelectorAll('.btn-manual-replace').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const replaceId = btn.dataset.replaceId;
        await saveWorkingDraftQuietly();
        const tid = encodeURIComponent(currentTrip?.trip_id || '');
        window.location.href = `suggestion.html?trip_id=${tid}&day=${activeDayNumber}&replace_item_id=${encodeURIComponent(replaceId)}&return_to=edit_plan`;
      });
    });

    // Bind Delete
    manualStopsListEl.querySelectorAll('.btn-stop-delete').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.dataset.deleteIdx);
        const removed = dayObj.items.splice(idx, 1)[0];
        renderDayTabs();
        renderManualStops();
        if (removed) {
          showFeedback(`Đã xóa "${removed.place_name}" khỏi Ngày ${activeDayNumber}. Bấm "Lưu thay đổi" để cập nhật.`, 'info');
        }
      });
    });
  }

  async function saveWorkingDraftQuietly() {
    if (!currentTrip) return;
    try {
      await tripsService.updateTripManualEdit(currentTrip.trip_id, workingDays);
    } catch {
      // Ignore silent pre-navigation save error
    }
  }

  // Tab Smart interactions (Category cards & feedback pills)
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
          ta.value = ta.value ? `${ta.value.trim()} ${transcript}` : transcript;
        }
      };
      rec.onerror = () => showToast('Không thể thu âm lúc này. Vui lòng nhập văn bản.', 'info', 2500);
      try { rec.start(); showToast('Đang nghe phản hồi của bạn...', 'info', 2000); } catch {}
    });
  }

  // "+ Thêm / Thay thế từ Explore" -> suggestion.html
  btnAddStop?.addEventListener('click', async () => {
    await saveWorkingDraftQuietly();
    const tid = encodeURIComponent(currentTrip?.trip_id || '');
    window.location.href = `suggestion.html?trip_id=${tid}&day=${activeDayNumber}&mode=add&return_to=edit_plan`;
  });

  // Save Manual Edit -> PUT /api/v1/trips/{trip_id}/manual-edit -> itinerary.html
  btnManualSubmit?.addEventListener('click', async () => {
    if (isSaving || !currentTrip) return;
    isSaving = true;
    setButtonLoading(btnManualSubmit, true, 'Đang lưu lịch trình...');
    showFeedback('');

    try {
      const res = await tripsService.updateTripManualEdit(currentTrip.trip_id, workingDays, {
        expected_revision: currentTrip.revision
      });
      const tid = encodeURIComponent(res?.updated_trip?.trip_id || currentTrip.trip_id);
      window.location.href = `itinerary.html?trip_id=${tid}&day=${encodeURIComponent(activeDayNumber)}&edited=1`;
    } catch (err) {
      isSaving = false;
      setButtonLoading(btnManualSubmit, false);
      const isConflict = err?.status === 409;
      const msg = isConflict && err?.code === 'CONCURRENT_MODIFICATION'
        ? `${err.message || 'Lịch trình vừa được cập nhật từ nơi khác.'} Vui lòng tải lại trang để đồng bộ bản mới nhất.`
        : err?.message || 'Không thể lưu thay đổi lúc này. Vui lòng thử lại.';
      showFeedback(msg, 'error');
      showToast(msg, 'error', isConflict ? 4500 : 3200);
    }
  });

  function renderSmartRejectStops() {
    if (!smartRejectStopsGroup || !smartRejectStopsList) return;
    const allStops = [];
    workingDays.forEach((d) => {
      (d.items || []).forEach((it) => {
        if (it?.item_id) {
          allStops.push({
            item_id: it.item_id,
            day_number: d.day_number,
            place_name: it.place_name || 'Địa điểm',
            time: `${it.start_time || ''} - ${it.end_time || ''}`.trim()
          });
        }
      });
    });

    if (allStops.length === 0) {
      smartRejectStopsGroup.style.display = 'none';
      smartRejectStopsList.innerHTML = '';
      return;
    }

    smartRejectStopsGroup.style.display = 'block';
    smartRejectStopsList.innerHTML = allStops
      .map(
        (s) => `
          <label class="edit-reject-stop-row">
            <input type="checkbox" class="smart-reject-stop-cb" value="${escapeHtml(s.item_id)}">
            <span><strong>Ngày ${escapeHtml(s.day_number)}</strong> (${escapeHtml(s.time)}) · ${escapeHtml(s.place_name)}</span>
          </label>
        `
      )
      .join('');
  }

  // Smart Replan Submit -> POST /api/v1/trips/{trip_id}/replan-feedback -> proposal.html
  btnSmartSubmit?.addEventListener('click', async () => {
    if (isSaving || !currentTrip) return;
    const selectedCategories = Array.from(document.querySelectorAll('.edit-category-card.selected'))
      .map((c) => c.dataset.cat)
      .filter(Boolean);
    const selectedTags = Array.from(document.querySelectorAll('.feedback-tag-pill.active')).map(
      (p) => p.dataset.tag || p.textContent.replace(/^✓\s*/, '').trim()
    );
    const rejectedItemIds = Array.from(document.querySelectorAll('.smart-reject-stop-cb:checked'))
      .map((cb) => cb.value)
      .filter(Boolean);
    const customFeedback = document.getElementById('customFeedbackInput')?.value?.trim() || '';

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

  // Bootstrap trip data (Skeleton + Error/Retry)
  async function loadEditPlanTrip() {
    if (manualStopsListEl) {
      renderLoadingState(manualStopsListEl, { message: 'Đang tải danh sách điểm dừng...', variant: 'skeleton', count: 3 });
    }
    try {
      const { trip } = await tripsService.getActiveTripOrById(urlTripId);
      currentTrip = trip || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);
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
      workingDays = JSON.parse(JSON.stringify(currentTrip.days || []));
      const matchedByDate = initialDateParam
        ? workingDays.find((d) => String(d.date || '').trim() === initialDateParam)
        : null;
      const matchedByNum = Number.isFinite(initialDayParam)
        ? workingDays.find((d) => Number(d.day_number) === initialDayParam)
        : null;
      activeDayNumber = Number(
        matchedByDate?.day_number || matchedByNum?.day_number || workingDays[0]?.day_number || 1
      );

      const cancelHref = `itinerary.html?trip_id=${encodeURIComponent(currentTrip.trip_id)}&day=${encodeURIComponent(activeDayNumber)}`;
      if (btnBack) btnBack.href = cancelHref;
      const btnCancel = document.getElementById('btnEditCancel');
      if (btnCancel) btnCancel.href = cancelHref;

      setActiveTab(initialTab);
      renderDayTabs();
      renderManualStops();
      renderSmartRejectStops();

      if (params.get('added') === '1') {
        showFeedback('✓ Đã cập nhật địa điểm mới từ Explore vào lịch trình! Bạn có thể sắp xếp lại hoặc bấm "Lưu thay đổi".', 'success');
      }
    } catch (err) {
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
