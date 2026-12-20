/**
 * // Đường dẫn: frontend/src/js/features/trips/checkin.js
 * TripWise - Location-based GPS Check-in (Geofencing <= 300m) & QA Mock GPS Toolbar
 * Gắn nút Check-in GPS + tiến độ thành viên lên từng thẻ điểm đến trong itinerary.html.
 */

import { isMockApiEnabled } from '../../core/config.js';
import { tripsService } from '../../services/trips.service.js';
import { groupService } from '../../services/group.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../../services/mock-data.js';
import {
  getCurrentPosition
  // Tạm ẩn chức năng Giả lập GPS (Mock Mode)
  // setMockLocation,
  // getMockLocation,
  // clearMockLocation
} from '../../native/geolocation.js';
import {
  setButtonLoading,
  showToast as showGlobalToast
} from '../../components/ui-state.js';

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function initCheckinFeature() {
  const timelineContainer = document.getElementById('itineraryTimelineContainer');
  // Tạm ẩn chức năng Giả lập GPS (Mock Mode)
  // const mockGpsSlot = document.getElementById('itineraryMockGpsSlot');
  const toastEl = document.getElementById('itineraryCheckinToast');

  if (!timelineContainer) return;

  let currentTrip = null;
  let currentDayObj = null;
  let toastTimer = null;

  function showToast(message, variant = 'success') {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.className = `itin-checkin-toast is-${variant} show`;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.classList.remove('show');
    }, 3600);
  }

  function getTotalMembersCount(trip) {
    if (Array.isArray(trip?.members) && trip.members.length > 0) {
      return trip.members.length;
    }
    try {
      const members = groupService.getTripMembers(trip?.trip_id);
      if (Array.isArray(members) && members.length > 0) return members.length;
    } catch {
      // Fallback below
    }
    const numPeople = Number(trip?.num_people);
    return Number.isFinite(numPeople) && numPeople > 0 ? numPeople : 1;
  }

  function applyCheckinUiState(btn, progressSpan, state) {
    if (btn) {
      const done = Boolean(state?.user_checked_in);
      btn.classList.toggle('is-checked-in', done);
      btn.textContent = done ? 'Đã Check-in ✓' : 'Check-in GPS';
      btn.disabled = done;
      if (done) {
        btn.setAttribute('aria-disabled', 'true');
      } else {
        btn.removeAttribute('aria-disabled');
      }
    }
    if (progressSpan) {
      const done = Boolean(state?.user_checked_in);
      progressSpan.classList.toggle('is-done', done);
      const labelEl = progressSpan.querySelector('span');
      if (labelEl && state?.progress_label) {
        labelEl.textContent = state.progress_label;
      }
    }
  }

  /* Tạm ẩn giao diện và chức năng Giả lập GPS (Mock Mode)
  function updateMockGpsStatusBadge() {
    const badge = document.getElementById('mockGpsStatusBadge');
    if (!badge) return;
    const mockLoc = getMockLocation();
    if (!mockLoc) {
      badge.textContent = 'Đang dùng GPS thật';
      badge.className = 'mock-gps-status-pill';
      return;
    }
    const modeLabel = sessionStorage.getItem('tripwise_mock_gps_label') || `${mockLoc.latitude.toFixed(4)}, ${mockLoc.longitude.toFixed(4)}`;
    badge.textContent = modeLabel;
    badge.className = 'mock-gps-status-pill is-active';
  }

  function renderMockGpsToolbar(dayObj) {
    if (!mockGpsSlot) return;
    if (!isMockApiEnabled()) {
      mockGpsSlot.style.display = 'none';
      mockGpsSlot.innerHTML = '';
      return;
    }

    const items = Array.isArray(dayObj?.items) ? dayObj.items : [];
    if (items.length === 0) {
      mockGpsSlot.style.display = 'none';
      return;
    }

    mockGpsSlot.style.display = 'block';
    const prevSelectedId = document.getElementById('selectMockGpsStop')?.value || items[0].item_id;

    mockGpsSlot.innerHTML = `
      <div class="itin-mock-gps-card" aria-label="Công cụ giả lập GPS cho chế độ Mock">
        <div class="mock-gps-head">
          <span class="mock-gps-title">🛰️ Giả lập GPS (Mock Mode)</span>
          <span class="mock-gps-status-pill" id="mockGpsStatusBadge">Đang dùng GPS thật</span>
        </div>
        <select id="selectMockGpsStop" class="mock-gps-select" aria-label="Chọn điểm đến để giả lập GPS">
          ${items
            .map(
              (it, i) => `
              <option value="${escapeHtml(it.item_id)}" ${it.item_id === prevSelectedId ? 'selected' : ''}>
                Điểm ${i + 1}: ${escapeHtml(it.place_name)}
              </option>
            `
            )
            .join('')}
        </select>
        <div class="mock-gps-actions">
          <button type="button" class="btn-mock-gps is-near" id="btnMockGpsNear">Gần điểm đến (&le; 50m)</button>
          <button type="button" class="btn-mock-gps is-far" id="btnMockGpsFar">Ở xa (&gt; 1.000m)</button>
          <button type="button" class="btn-mock-gps is-reset" id="btnMockGpsReset" title="Xóa giả lập để dùng GPS thật">Reset</button>
        </div>
      </div>
    `;

    const selectEl = document.getElementById('selectMockGpsStop');
    const getSelectedItem = () => items.find((it) => it.item_id === selectEl?.value) || items[0];

    document.getElementById('btnMockGpsNear')?.addEventListener('click', () => {
      const target = getSelectedItem();
      if (!target) return;
      // Dịch chuyển ~31m so với tọa độ mục tiêu
      setMockLocation({
        latitude: Number(target.latitude) + 0.0002,
        longitude: Number(target.longitude) + 0.0002,
        accuracy_meters: 12
      });
      sessionStorage.setItem('tripwise_mock_gps_label', `Gần ${target.place_name} (~31m)`);
      updateMockGpsStatusBadge();
      showToast(`📍 Đã đặt GPS giả lập gần ${target.place_name} (~31m)`, 'info');
    });

    document.getElementById('btnMockGpsFar')?.addEventListener('click', () => {
      const target = getSelectedItem();
      if (!target) return;
      // Dịch chuyển ~1.580m so với tọa độ mục tiêu
      setMockLocation({
        latitude: Number(target.latitude) + 0.013,
        longitude: Number(target.longitude) + 0.006,
        accuracy_meters: 18
      });
      sessionStorage.setItem('tripwise_mock_gps_label', `Xa ${target.place_name} (>1.500m)`);
      updateMockGpsStatusBadge();
      showToast(`📍 Đã đặt GPS giả lập ở xa ${target.place_name} (> 1.500m)`, 'info');
    });

    document.getElementById('btnMockGpsReset')?.addEventListener('click', () => {
      clearMockLocation();
      sessionStorage.removeItem('tripwise_mock_gps_label');
      updateMockGpsStatusBadge();
      showToast('🛰️ Đã tắt giả lập — quay về GPS thật của thiết bị', 'info');
    });

    updateMockGpsStatusBadge();
  }
  */

  function hydrateCheckinRows(trip, dayObj) {
    if (!trip) return;
    currentTrip = trip;
    currentDayObj = dayObj;

    const totalMembers = getTotalMembersCount(trip);
    const dayItemsById = new Map();
    (Array.isArray(dayObj?.items) ? dayObj.items : []).forEach((it) => {
      if (it?.item_id) dayItemsById.set(it.item_id, it);
    });
    const rows = timelineContainer.querySelectorAll('.timeline-stop-row[data-item-id]');

    rows.forEach((row) => {
      const card = row.querySelector('.timeline-card-main');
      card?.querySelector('.itin-checkin-row')?.remove();
    });
    // Preserve clean DRAFT/COMPLETED cards; expose real GPS Check-in controls on ACTIVE trips
    if (String(trip?.status || '').toUpperCase() !== 'ACTIVE') {
      return;
    }

    rows.forEach((row) => {
      const itemId = row.dataset.itemId;
      const card = row.querySelector('.timeline-card-main');
      if (!itemId || !card) return;
      const detailsHost = card.querySelector('.itin-card-collapsible') || card;

      // Xóa thanh check-in cũ nếu đã tồn tại để render mới sạch
      card.querySelector('.itin-checkin-row')?.remove();

      const itemObj = dayItemsById.get(itemId);
      let state = tripsService.getItemCheckinState(trip.trip_id, itemId, totalMembers);
      if (!isMockApiEnabled()) {
        const srvTotal = Number(itemObj?.total_members) || state.total_members || totalMembers;
        const srvChecked =
          itemObj?.checked_in_count !== undefined && itemObj?.checked_in_count !== null
            ? Number(itemObj.checked_in_count)
            : state.checked_in_count || 0;
        const srvUserChecked =
          typeof itemObj?.user_checked_in === 'boolean'
            ? itemObj.user_checked_in
            : Boolean(state.user_checked_in);
        state = {
          user_checked_in: srvUserChecked,
          checked_in_count: srvChecked,
          total_members: srvTotal,
          progress_label: itemObj?.progress_label || `${srvChecked}/${srvTotal} thành viên đã đến`
        };
      }
      const wrap = document.createElement('div');
      wrap.className = 'itin-checkin-row';
      wrap.dataset.checkinItemId = itemId;

      wrap.innerHTML = `
        <span class="itin-checkin-progress ${state.user_checked_in ? 'is-done' : ''}" data-progress-for="${escapeHtml(itemId)}">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path>
            <circle cx="9" cy="7" r="4"></circle>
            <path d="M22 21v-2a4 4 0 0 0-3-3.87"></path>
            <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
          </svg>
          <span>${escapeHtml(state.progress_label)}</span>
        </span>
        <button
          type="button"
          class="btn-itin-checkin ${state.user_checked_in ? 'is-checked-in' : ''}"
          data-checkin-btn="${escapeHtml(itemId)}"
          ${state.user_checked_in ? 'disabled aria-disabled="true"' : ''}
        >
          ${state.user_checked_in ? 'Đã Check-in ✓' : 'Check-in GPS'}
        </button>
      `;

      const btn = wrap.querySelector('.btn-itin-checkin');
      const progressSpan = wrap.querySelector('.itin-checkin-progress');

      if (!isMockApiEnabled() && trip.trip_id) {
        tripsService.fetchItemCheckinProgress(trip.trip_id, itemId).then((serverState) => {
          if (!serverState || currentTrip?.trip_id !== trip.trip_id) return;
          applyCheckinUiState(btn, progressSpan, serverState);
        });
      }

      if (btn) {
        btn.addEventListener('click', async () => {
          if (btn.disabled) return;
          btn.classList.add('is-loading');
          setButtonLoading(btn, true, 'Đang xác định vị trí GPS...');

          try {
            const pos = await getCurrentPosition({ enableHighAccuracy: true, timeout: 10000 });
            const latestTotal = getTotalMembersCount(currentTrip);
            const result = await tripsService.checkInAtPlace(currentTrip.trip_id, itemId, pos, {
              totalMembers: latestTotal
            });

            setButtonLoading(btn, false);
            btn.classList.remove('is-loading');
            applyCheckinUiState(btn, progressSpan, {
              user_checked_in: true,
              progress_label: result.progress_label
            });

            if (result.schedule_adjusted && Array.isArray(result.updated_items) && result.updated_items.length > 0) {
              const adjustedTrip = tripsService.applyCheckinScheduleAdjustments(
                currentTrip,
                result.updated_items
              );
              currentTrip = adjustedTrip;
              document.dispatchEvent(
                new CustomEvent('tripwise:trip-updated', {
                  detail: {
                    trip: adjustedTrip,
                    source: 'checkin-adjusted',
                    updatedItems: result.updated_items
                  }
                })
              );
              showToast(
                `✓ Check-in thành công (cách ${result.distance_meters}m)! Đã tự động điều chỉnh khung giờ cho ${result.updated_items.length} điểm tiếp theo.`,
                'success'
              );
            } else {
              showToast(
                `✓ Check-in thành công (cách ${result.distance_meters}m)! Tiến độ: ${result.progress_label}.`,
                'success'
              );
            }
          } catch (err) {
            setButtonLoading(btn, false);
            btn.classList.remove('is-loading');
            if (err?.status === 409 || err?.code === 'ALREADY_CHECKED_IN') {
              btn.classList.add('is-checked-in');
              btn.textContent = 'Đã Check-in ✓';
              btn.disabled = true;
              btn.setAttribute('aria-disabled', 'true');
            } else {
              btn.disabled = false;
              btn.textContent = 'Check-in GPS';
            }
            const errMsg = err?.message || 'Không thể Check-in GPS lúc này.';
            showToast(`⚠️ ${errMsg}`, 'error');
            if (err?.code === 'GPS_PERMISSION_DENIED') {
              showGlobalToast(errMsg, 'warning', 4000);
            }
          }
        });
      }

      detailsHost.appendChild(wrap);
    });

    // Tạm ẩn thanh công cụ Giả lập GPS (Mock Mode)
    // renderMockGpsToolbar(dayObj);
  }

  document.addEventListener('tripwise:itinerary-rendered', (e) => {
    const { trip, dayObj } = e.detail || {};
    if (trip) {
      hydrateCheckinRows(trip, dayObj);
    }
  });

  // Fallback nếu itinerary.js đã render xong trước khi checkin.js chạy
  if (timelineContainer.querySelectorAll('.timeline-stop-row[data-item-id]').length > 0) {
    const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);
    if (active) {
      hydrateCheckinRows(active, active?.days?.[0]);
    }
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initCheckinFeature);
} else {
  initCheckinFeature();
}
