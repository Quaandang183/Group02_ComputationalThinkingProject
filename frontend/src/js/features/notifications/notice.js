/**
 * // Đường dẫn: frontend/src/js/features/notifications/notice.js
 * TripWise - Smart Notice Drawer/Overlay Controller
 * Đồng bộ badge chưa đọc trên Header, bộ lọc Tất cả / Chưa đọc,
 * đổi màu thẻ Chưa đọc -> Đã đọc tức thì, và nút "Chấp nhận đổi điểm đến".
 */

import { escapeHtml, getCurrentUser } from '../../core/auth-storage.js';
import { notificationsService } from '../../services/notifications.service.js';
import { tripsService, canManageTrip, formatTripCost } from '../../services/trips.service.js';
import {
  renderLoadingState,
  renderEmptyState,
  renderErrorState,
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

function findTripItemById(trip, itemId) {
  if (!trip || !itemId || !Array.isArray(trip.days)) return null;
  for (const day of trip.days) {
    const found = (day.items || []).find((it) => it.item_id === itemId);
    if (found) return found;
  }
  return null;
}

function buildConflictDeltaInfo(notification, activeTrip) {
  const payload = notification?.conflict_payload || {};
  const suggested = payload.suggested_place || {};
  const currentItem = findTripItemById(activeTrip, payload.item_id);

  let timeDeltaText = '';
  if (payload.time_diff_label) {
    timeDeltaText = String(payload.time_diff_label);
  } else if (payload.time_delta_minutes !== undefined && payload.time_delta_minutes !== null && Number.isFinite(Number(payload.time_delta_minutes))) {
    const mins = Number(payload.time_delta_minutes);
    timeDeltaText = mins === 0 ? 'Thời gian: không đổi' : `Thời gian: ${mins > 0 ? `+${mins}` : mins} phút`;
  } else if (suggested.travel_time_minutes !== undefined && suggested.travel_time_minutes !== null) {
    timeDeltaText = `Di chuyển dự kiến: ~${Number(suggested.travel_time_minutes)} phút`;
  }

  let costDeltaText = '';
  if (payload.cost_diff_label) {
    costDeltaText = String(payload.cost_diff_label);
  } else if (payload.cost_delta_vnd !== undefined && payload.cost_delta_vnd !== null && Number.isFinite(Number(payload.cost_delta_vnd))) {
    const diff = Number(payload.cost_delta_vnd);
    if (diff === 0) {
      costDeltaText = 'Chi phí: không đổi';
    } else {
      const sign = diff > 0 ? '+' : '-';
      costDeltaText = `Chi phí: ${sign}${formatTripCost(Math.abs(diff))}`;
    }
  } else if (suggested.estimated_cost !== undefined && suggested.estimated_cost !== null) {
    if (currentItem && currentItem.estimated_cost !== undefined && currentItem.estimated_cost !== null) {
      const diff = Number(suggested.estimated_cost) - Number(currentItem.estimated_cost);
      if (Number.isFinite(diff)) {
        costDeltaText =
          diff === 0
            ? 'Chi phí: không đổi'
            : `Chi phí: ${diff > 0 ? '+' : '-'}${formatTripCost(Math.abs(diff))}`;
      }
    } else {
      costDeltaText = `Chi phí điểm mới: ${formatTripCost(suggested.estimated_cost)}`;
    }
  }

  const reasonText =
    payload.reason_label ||
    (payload.reason ? `Cảnh báo: ${payload.reason}` : '');

  return { reasonText, timeDeltaText, costDeltaText };
}

function formatTodayHeaderVN() {
  const now = new Date();
  const dd = String(now.getDate()).padStart(2, '0');
  const mm = String(now.getMonth() + 1).padStart(2, '0');
  return `Hôm nay, ${dd}/${mm}`;
}

function resolveContextTripForNotices() {
  const urlTripId =
    typeof window !== 'undefined'
      ? (new URLSearchParams(window.location.search).get('trip_id') || '').trim()
      : '';
  return (
    [tripsService.getActiveTrip(), tripsService.getCurrentDraftTrip()].find(
      (t) => t && (!urlTripId || t.trip_id === urlTripId)
    ) || null
  );
}

function formatNotifTime(isoStr) {
  if (!isoStr) return 'Vừa xong';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  return `${hh}:${mm} · ${dd}/${mo}`;
}

function getTypeMeta(type) {
  switch (type) {
    case 'WEATHER_ALERT':
      return {
        label: 'Thời tiết',
        iconClass: 'rain',
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#162844" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242"></path><path d="M16 14v6"></path><path d="M8 14v6"></path><path d="M12 16v6"></path></svg>'
      };
    case 'TRAFFIC_ALERT':
      return {
        label: 'Giao thông',
        iconClass: 'car',
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#854D0E" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 17h2c.6 0 1-.4 1-1v-3c0-.9-.7-1.7-1.5-1.9C18.7 10.6 16 10 16 10s-1.3-1.4-2.2-2.3c-.5-.4-1.1-.7-1.8-.7H5c-.6 0-1.1.4-1.4.9l-1.4 2.9A3.7 3.7 0 0 0 2 12v4c0 .6.4 1 1 1h2"></path><circle cx="7" cy="17" r="2"></circle><path d="M9 17h6"></path><circle cx="17" cy="17" r="2"></circle></svg>'
      };
    case 'GROUP_ACTIVITY':
      return {
        label: 'Nhóm',
        iconClass: 'group',
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#D85A2B" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><path d="M22 21v-2a4 4 0 0 0-3-3.87"></path><path d="M16 3.13a4 4 0 0 1 0 7.75"></path></svg>'
      };
    default:
      return {
        label: 'Nhắc lịch',
        iconClass: 'remind',
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#162844" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>'
      };
  }
}

let isInitialized = false;

export function initSmartNotice() {
  initGlobalNetworkAndKeyboardGuard();
  const rawBellBtn = document.getElementById('btnOpenNotification');
  const panel = document.getElementById('notificationDropdownPanel');
  if (!rawBellBtn || !panel) return;
  if (panel.dataset.smartNoticeBound === 'true') return;
  panel.dataset.smartNoticeBound = 'true';

  // Thay thế nút chuông bằng bản sạch để loại bỏ mọi listener inline cũ gây double-toggle
  const bellBtn = rawBellBtn.cloneNode(true);
  rawBellBtn.parentNode?.replaceChild(bellBtn, rawBellBtn);

  const badgeEl = bellBtn.querySelector('.notif-badge-pill');

  let notifications = [];
  let unreadCount = 0;
  let activeFilter = 'all'; // 'all' | 'unread'
  let statusNoticeText = '';
  let isLoadingNotifs = false;
  let loadErrorMsg = '';

  function updateHeaderBadge(count) {
    unreadCount = Math.max(0, Number(count) || 0);
    if (!badgeEl) return;
    if (unreadCount <= 0) {
      badgeEl.textContent = '0';
      badgeEl.style.display = 'none';
    } else {
      badgeEl.textContent = unreadCount > 99 ? '99+' : String(unreadCount);
      badgeEl.style.display = 'flex';
    }
  }

  function renderPanel() {
    const filtered = activeFilter === 'unread' ? notifications.filter((n) => !n.is_read) : notifications;
    const badgeNum = unreadCount > 0 ? unreadCount : notifications.length;
    const unreadPadded = String(unreadCount).padStart(2, '0');

    panel.innerHTML = `
      <div class="notif-popup-scroll-wrap">
        <div class="notif-popup-hero">
          <div class="trip-hero-bg-clip" aria-hidden="true">
            <svg class="trip-hero-deco-waves" viewBox="0 0 393 120" fill="none" preserveAspectRatio="none" aria-hidden="true">
              <path d="M-20 26 C60 4, 145 50, 235 24 C310 2, 360 22, 415 38" stroke="rgba(246,200,143,0.18)" stroke-width="1.2"/>
              <path d="M-20 58 C75 30, 165 82, 265 54 C335 32, 380 54, 415 68" stroke="rgba(255,255,255,0.1)" stroke-width="1.1"/>
              <path d="M-15 92 C85 68, 195 104, 305 82 C355 72, 390 88, 415 96" stroke="rgba(246,200,143,0.16)" stroke-width="1.1" stroke-dasharray="3 4"/>
              <circle cx="332" cy="36" r="36" stroke="rgba(246,200,143,0.18)" stroke-width="1.2"/>
              <circle cx="332" cy="36" r="62" stroke="rgba(255,255,255,0.09)" stroke-width="1"/>
            </svg>
          </div>
          <div class="notif-popup-hero-row">
            <button type="button" class="notif-popup-back-btn" id="btnSmartNoticeClose" aria-label="Quay lại" title="Đóng thông báo">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#162844" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M19 12H5"></path>
                <path d="m12 19-7-7 7-7"></path>
              </svg>
            </button>
            <h2 class="notif-popup-title">Thông báo</h2>
            <span class="notif-popup-count-pill" aria-label="${badgeNum} thông báo">${badgeNum}</span>
          </div>
        </div>

        <div class="notif-popup-body">
          <div class="notif-popup-section-head">
            <span class="notif-popup-date">${escapeHtml(formatTodayHeaderVN())}</span>
            <span class="notif-popup-unread-txt">${unreadPadded} chưa đọc</span>
          </div>

          <div class="sn-filter-bar">
            <div class="sn-filter-row" role="tablist">
              <button type="button" class="sn-filter-pill ${activeFilter === 'all' ? 'active' : ''}" data-notice-filter="all" aria-selected="${activeFilter === 'all'}">
                Tất cả (${notifications.length})
              </button>
              <button type="button" class="sn-filter-pill ${activeFilter === 'unread' ? 'active' : ''}" data-notice-filter="unread" aria-selected="${activeFilter === 'unread'}">
                Chưa đọc (${unreadCount})
              </button>
            </div>
            ${unreadCount > 0 ? '<button type="button" class="sn-btn-mark-all" id="btnSmartNoticeMarkAll">Đọc hết</button>' : ''}
          </div>

          ${statusNoticeText ? `<div class="sn-feedback-banner" id="snFeedbackBanner" role="status">${escapeHtml(statusNoticeText)}</div>` : ''}

          <div class="sn-list" id="snNotificationsList">
            ${
              isLoadingNotifs || loadErrorMsg || filtered.length === 0
                ? ''
                : filtered
                    .map((n, idx) => {
                      const meta = getTypeMeta(n.type);
                      const stateClass = n.is_read ? 'is-read' : 'is-unread';
                      const suggested = n.conflict_payload?.suggested_place;
                      const activeTrip = resolveContextTripForNotices();
                      const isConflictActive = Boolean(n.action_required && suggested && !n.resolved && !n.dismissed);
                      const isManager =
                        typeof n.can_resolve === 'boolean'
                          ? n.can_resolve
                          : canManageTrip(activeTrip, getCurrentUser());
                      const deltaInfo = isConflictActive ? buildConflictDeltaInfo(n, activeTrip) : null;
                      const isTraffic = n.type === 'TRAFFIC_ALERT';
                      const primaryCtaLabel = isTraffic ? 'Đổi đường đi' : 'Đổi điểm đến';

                      return `
                        <article
                          class="sn-card notif-popup-card ${stateClass}"
                          data-notif-id="${escapeHtml(n.notification_id)}"
                          data-is-read="${n.is_read ? 'true' : 'false'}"
                          tabindex="0"
                        >
                          <div class="notif-popup-card-top">
                            <div class="notif-sculptural-icon ${meta.iconClass}">${meta.svg}</div>
                            <div class="notif-popup-card-head">
                              <h3 class="notif-popup-card-title">${escapeHtml(n.title)}</h3>
                              <div class="notif-popup-card-meta">
                                <span class="notif-popup-smart-tag">Gợi ý thông minh</span>
                                <span class="notif-popup-time">${escapeHtml(formatNotifTime(n.created_at))}</span>
                              </div>
                            </div>
                          </div>

                          <p class="notif-popup-card-desc">${escapeHtml(n.message)}</p>

                          ${
                            isConflictActive
                              ? `
                            <div class="sn-conflict-box" data-conflict-box="${escapeHtml(n.notification_id)}">
                              ${
                                deltaInfo?.reasonText
                                  ? `<div class="sn-conflict-reason">Lý do: ${escapeHtml(deltaInfo.reasonText)}</div>`
                                  : ''
                              }
                              <div class="sn-suggested-label">Phương án thay thế: <strong>${escapeHtml(suggested.place_name)}</strong></div>
                              ${
                                deltaInfo?.timeDeltaText || deltaInfo?.costDeltaText
                                  ? `<div class="sn-conflict-deltas">
                                      ${deltaInfo.timeDeltaText ? `<span class="sn-delta-pill">${escapeHtml(deltaInfo.timeDeltaText)}</span>` : ''}
                                      ${deltaInfo.costDeltaText ? `<span class="sn-delta-pill">${escapeHtml(deltaInfo.costDeltaText)}</span>` : ''}
                                    </div>`
                                  : ''
                              }
                              ${
                                isManager
                                  ? `<div class="notif-popup-card-actions">
                                      <button
                                        type="button"
                                        class="notif-btn-view btn-sn-reject"
                                        data-resolve-notif="${escapeHtml(n.notification_id)}"
                                        data-resolve-item="${escapeHtml(n.conflict_payload?.item_id || '')}"
                                        data-resolve-accept="false"
                                      >
                                        Từ chối
                                      </button>
                                      <button
                                        type="button"
                                        class="notif-btn-primary ${isTraffic || idx > 0 ? 'is-navy' : 'is-orange'} btn-sn-resolve"
                                        data-resolve-notif="${escapeHtml(n.notification_id)}"
                                        data-resolve-item="${escapeHtml(n.conflict_payload?.item_id || '')}"
                                        data-resolve-accept="true"
                                      >
                                        <span>${primaryCtaLabel}</span>
                                      </button>
                                    </div>`
                                  : `<div class="sn-rbac-readonly" data-rbac-readonly="true">Chỉ xem · Chỉ Trưởng nhóm (OWNER) được xác nhận hoặc từ chối thay đổi lịch chung.</div>`
                              }
                            </div>
                          `
                              : n.resolved
                                ? '<div class="sn-resolved-pill">✓ Đã cập nhật lịch trình bằng điểm thay thế</div>'
                                : n.dismissed
                                  ? '<div class="sn-dismissed-pill">✕ Đã từ chối đề xuất thay đổi (giữ lịch trình cũ)</div>'
                                  : `<div class="notif-popup-card-actions"><button type="button" class="notif-btn-view btn-notif-mark-read">${n.is_read ? 'Đã xem' : 'Xem'}</button></div>`
                          }
                        </article>
                      `;
                    })
                    .join('')
            }
          </div>

          <div class="notif-popup-yesterday-card" style="margin-top: 12px;">
            <div class="notif-popup-yesterday-text">
              ${notifications.length > 0 ? `Đang đồng bộ ${notifications.length} thông báo chuyến đi` : 'Cập nhật cảnh báo thời tiết & lộ trình'}
            </div>
            <button type="button" class="notif-popup-cal-btn" id="btnSmartNoticeRefresh" title="Làm mới thông báo" aria-label="Làm mới thông báo">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#8C583A" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M8 2v4M16 2v4M3 10h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"></path>
                <path d="m9 16 2 2 4-4"></path>
              </svg>
            </button>
          </div>
        </div>
      </div>
    `;

    const listEl = panel.querySelector('#snNotificationsList');
    if (listEl) {
      if (isLoadingNotifs) {
        renderLoadingState(listEl, { message: 'Đang tải thông báo...', variant: 'skeleton', count: 2 });
      } else if (loadErrorMsg) {
        renderErrorState(listEl, {
          title: 'Không thể tải thông báo',
          message: loadErrorMsg,
          onRetry: () => refreshNotifications(true),
          compact: true
        });
      } else if (filtered.length === 0) {
        renderEmptyState(listEl, {
          title: activeFilter === 'unread' ? 'Không có thông báo chưa đọc' : 'Chưa có thông báo nào',
          description:
            activeFilter === 'unread'
              ? 'Bạn đã xem hết tất cả cảnh báo thời tiết và lịch trình mới nhất.'
              : 'TripWise sẽ thông báo ngay khi có cập nhật thời tiết, giao thông hoặc hoạt động nhóm.',
          icon: 'bell',
          actionLabel: activeFilter === 'unread' ? 'Xem tất cả thông báo' : '',
          onAction:
            activeFilter === 'unread'
              ? () => {
                  activeFilter = 'all';
                  renderPanel();
                }
              : null,
          compact: true
        });
      }
    }

    // Bind filter tabs
    panel.querySelectorAll('.sn-filter-pill').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        activeFilter = btn.dataset.noticeFilter || 'all';
        renderPanel();
      });
    });

    // Bind close & refresh buttons
    panel.querySelector('#btnSmartNoticeClose')?.addEventListener('click', (e) => {
      e.stopPropagation();
      panel.classList.remove('open', 'active');
      bellBtn.classList.remove('active');
    });

    panel.querySelector('#btnSmartNoticeRefresh')?.addEventListener('click', (e) => {
      e.stopPropagation();
      refreshNotifications(true, true);
    });

    // Bind mark all read
    panel.querySelector('#btnSmartNoticeMarkAll')?.addEventListener('click', async (e) => {
      e.stopPropagation();
      const markBtn = e.currentTarget;
      setButtonLoading(markBtn, true, 'Đang lưu...');
      try {
        const res = await notificationsService.markAllAsRead();
        notifications = res.notifications || notifications;
        statusNoticeText = 'Đã đánh dấu đọc toàn bộ thông báo.';
        updateHeaderBadge(res.unread_count);
        renderPanel();
      } catch (err) {
        setButtonLoading(markBtn, false);
        showToast(err?.message || 'Không thể đánh dấu đã đọc lúc này.', 'error');
      }
    });

    // Bind card click -> mark as read immediately (Chưa đọc -> Đã đọc)
    panel.querySelectorAll('.sn-card').forEach((card) => {
      card.addEventListener('click', async (e) => {
        if (e.target.closest('.btn-sn-resolve') || e.target.closest('.btn-sn-reject')) return;
        e.stopPropagation();
        const id = String(card.dataset.notifId || '').trim();
        if (!id || id === 'undefined' || id === 'null') return;
        const item = notifications.find((n) => n.notification_id === id);
        if (!item || item.is_read) return;

        try {
          const res = await notificationsService.markAsRead(id);
          if (res) {
            notifications = res.notifications || notifications;
            updateHeaderBadge(res.unread_count);
            renderPanel();
          }
        } catch (err) {
          showToast(err?.message || 'Không thể đánh dấu đã đọc lúc này.', 'error');
        }
      });
    });

    // Bind "Chấp nhận đổi điểm" & "Từ chối" buttons (chỉ hiển thị cho OWNER/quản trị chuyến đi)
    panel.querySelectorAll('.btn-sn-resolve, .btn-sn-reject').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (btn.disabled) return;
        const notifId = String(btn.dataset.resolveNotif || '').trim();
        const itemId = String(btn.dataset.resolveItem || '').trim();
        const acceptAlternative = btn.dataset.resolveAccept !== 'false';
        if (!notifId || notifId === 'undefined' || notifId === 'null') {
          showToast('Thiếu mã thông báo hợp lệ để xử lý.', 'error');
          return;
        }

        const siblingBtns = btn.closest('.sn-conflict-actions')?.querySelectorAll('button') || [btn];
        siblingBtns.forEach((b) => {
          b.disabled = true;
        });
        setButtonLoading(btn, true, acceptAlternative ? 'Đang cập nhật...' : 'Đang từ chối...');

        try {
          const urlTripId =
            typeof window !== 'undefined'
              ? (new URLSearchParams(window.location.search).get('trip_id') || '').trim()
              : '';
          const activeTrip = resolveContextTripForNotices();
          const res = await notificationsService.resolveScheduleConflict({
            trip_id: urlTripId || activeTrip?.trip_id,
            notification_id: notifId,
            item_id: itemId,
            accept_alternative: acceptAlternative,
            expected_revision: activeTrip?.revision
          });

          notifications = res.notifications || notifications;
          statusNoticeText =
            res.summary ||
            (acceptAlternative
              ? 'Đã cập nhật địa điểm thay thế vào lịch trình!'
              : 'Đã từ chối đề xuất thay đổi, giữ nguyên lịch trình hiện tại.');
          updateHeaderBadge(res.unread_count);
          renderPanel();
          showToast(statusNoticeText, acceptAlternative ? 'success' : 'info');

          // Chỉ cập nhật lịch trình chung sau khi API xác nhận thành công (accept_alternative === true)
          if (acceptAlternative && res.updated_trip) {
            document.dispatchEvent(
              new CustomEvent('tripwise:trip-updated', {
                detail: { trip: res.updated_trip, source: 'smart-notice', replacedItemId: res.replaced_item_id }
              })
            );
          }
        } catch (err) {
          setButtonLoading(btn, false);
          siblingBtns.forEach((b) => {
            b.disabled = false;
          });
          statusNoticeText = err?.message || 'Không thể xử lý cảnh báo lịch trình lúc này.';
          showToast(statusNoticeText, 'error');
          renderPanel();
        }
      });
    });
  }

  async function refreshNotifications(showSkeleton = false, triggerServerRefresh = false) {
    loadErrorMsg = '';
    if (showSkeleton) {
      isLoadingNotifs = true;
      renderPanel();
    }
    try {
      const urlTripId =
        typeof window !== 'undefined'
          ? (new URLSearchParams(window.location.search).get('trip_id') || '').trim()
          : '';
      const activeTrip = resolveContextTripForNotices();
      const data = await notificationsService.fetchNotifications(urlTripId || activeTrip?.trip_id || '', {
        refresh: Boolean(triggerServerRefresh)
      });
      notifications = data.notifications || [];
      isLoadingNotifs = false;
      updateHeaderBadge(data.unread_count);
      renderPanel();
    } catch (err) {
      isLoadingNotifs = false;
      loadErrorMsg = err?.message || 'Không thể tải danh sách thông báo. Vui lòng thử lại.';
      console.warn('[notice.js] Lỗi tải thông báo:', loadErrorMsg);
      renderPanel();
    }
  }

  // Toggle open/close dropdown
  bellBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const isOpen = panel.classList.toggle('open');
    bellBtn.classList.toggle('active', isOpen);
    if (isOpen) {
      statusNoticeText = '';
      refreshNotifications(notifications.length === 0);
    }
  });

  document.addEventListener('click', (e) => {
    if (!panel.contains(e.target) && !bellBtn.contains(e.target)) {
      panel.classList.remove('open');
      bellBtn.classList.remove('active');
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && panel.classList.contains('open')) {
      panel.classList.remove('open');
      bellBtn.classList.remove('active');
    }
  });

  document.addEventListener('tripwise:itinerary-rendered', () => {
    if (notifications.length > 0) renderPanel();
  });

  document.addEventListener('tripwise:trip-updated', () => {
    if (notifications.length > 0) renderPanel();
  });

  refreshNotifications();
  isInitialized = true;
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => initSmartNotice());
} else {
  initSmartNotice();
}

document.addEventListener('tripwise:header-mounted', () => {
  initSmartNotice();
});
