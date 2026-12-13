/**
 * // Đường dẫn: frontend/src/js/features/notifications/notice.js
 * TripWise - Smart Notice Drawer/Overlay Controller
 * Đồng bộ badge chưa đọc trên Header, bộ lọc Tất cả / Chưa đọc,
 * đổi màu thẻ Chưa đọc -> Đã đọc tức thì, và nút "Chấp nhận đổi điểm đến".
 */

import { notificationsService } from '../../services/notifications.service.js';
import { tripsService } from '../../services/trips.service.js';
import {
  renderLoadingState,
  renderEmptyState,
  renderErrorState,
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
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
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#1E3F20" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242"></path><path d="M16 14v6"></path><path d="M8 14v6"></path><path d="M12 16v6"></path></svg>'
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
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#0B8457" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><path d="M22 21v-2a4 4 0 0 0-3-3.87"></path><path d="M16 3.13a4 4 0 0 1 0 7.75"></path></svg>'
      };
    default:
      return {
        label: 'Nhắc lịch',
        iconClass: 'remind',
        svg: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#2D4D32" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>'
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

    panel.innerHTML = `
      <div class="sn-header">
        <div class="sn-header-top">
          <div>
            <div class="sn-title">Thông báo thông minh</div>
            <div class="sn-subtitle">${unreadCount > 0 ? `${unreadCount} thông báo chưa đọc` : 'Bạn đã xem tất cả thông báo'}</div>
          </div>
          <div class="sn-header-actions">
            ${unreadCount > 0 ? '<button type="button" class="sn-btn-mark-all" id="btnSmartNoticeMarkAll">Đọc hết</button>' : ''}
            <button type="button" class="sn-btn-close" id="btnSmartNoticeClose" aria-label="Đóng thông báo">✕</button>
          </div>
        </div>

        <div class="sn-filter-row" role="tablist">
          <button type="button" class="sn-filter-pill ${activeFilter === 'all' ? 'active' : ''}" data-notice-filter="all" aria-selected="${activeFilter === 'all'}">
            Tất cả (${notifications.length})
          </button>
          <button type="button" class="sn-filter-pill ${activeFilter === 'unread' ? 'active' : ''}" data-notice-filter="unread" aria-selected="${activeFilter === 'unread'}">
            Chưa đọc (${unreadCount})
          </button>
        </div>

        ${statusNoticeText ? `<div class="sn-feedback-banner" id="snFeedbackBanner" role="status">${escapeHtml(statusNoticeText)}</div>` : ''}
      </div>

      <div class="sn-list" id="snNotificationsList">
        ${
          isLoadingNotifs || loadErrorMsg || filtered.length === 0
            ? ''
            : filtered
                .map((n) => {
                  const meta = getTypeMeta(n.type);
                  const stateClass = n.is_read ? 'is-read' : 'is-unread';
                  const suggested = n.conflict_payload?.suggested_place;
                  const canResolve = Boolean(n.action_required && suggested && !n.resolved);

                  return `
                    <article
                      class="sn-card ${stateClass}"
                      data-notif-id="${escapeHtml(n.notification_id)}"
                      data-is-read="${n.is_read ? 'true' : 'false'}"
                      tabindex="0"
                    >
                      <div class="sn-card-head">
                        <div class="notif-sculptural-icon ${meta.iconClass}">${meta.svg}</div>
                        <div class="sn-card-head-body">
                          <div class="sn-card-meta-row">
                            <span class="sn-type-tag">${escapeHtml(meta.label)}</span>
                            <span class="sn-state-badge ${stateClass}">${n.is_read ? 'Đã đọc' : 'Chưa đọc'}</span>
                            <span class="sn-time-txt">${escapeHtml(formatNotifTime(n.created_at))}</span>
                          </div>
                          <h3 class="sn-card-title">${escapeHtml(n.title)}</h3>
                        </div>
                      </div>

                      <p class="sn-card-desc">${escapeHtml(n.message)}</p>

                      ${
                        canResolve
                          ? `
                        <div class="sn-conflict-box">
                          <div class="sn-suggested-label">Đề xuất thay thế: <strong>${escapeHtml(suggested.place_name)}</strong></div>
                          <button
                            type="button"
                            class="btn-sn-resolve"
                            data-resolve-notif="${escapeHtml(n.notification_id)}"
                            data-resolve-item="${escapeHtml(n.conflict_payload?.item_id || '')}"
                          >
                            <span>Chấp nhận đổi điểm đến</span>
                            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>
                          </button>
                        </div>
                      `
                          : n.resolved
                            ? '<div class="sn-resolved-pill">✓ Đã cập nhật lịch trình bằng điểm thay thế</div>'
                            : ''
                      }
                    </article>
                  `;
                })
                .join('')
        }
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

    // Bind close button
    panel.querySelector('#btnSmartNoticeClose')?.addEventListener('click', (e) => {
      e.stopPropagation();
      panel.classList.remove('open');
      bellBtn.classList.remove('active');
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
        if (e.target.closest('.btn-sn-resolve')) return;
        e.stopPropagation();
        const id = card.dataset.notifId;
        const item = notifications.find((n) => n.notification_id === id);
        if (!item || item.is_read) return;

        const res = await notificationsService.markAsRead(id);
        if (res) {
          notifications = res.notifications || notifications;
          updateHeaderBadge(res.unread_count);
          renderPanel();
        }
      });
    });

    // Bind "Chấp nhận đổi điểm đến" button -> resolve conflict + live re-render trip
    panel.querySelectorAll('.btn-sn-resolve').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (btn.disabled) return;
        const notifId = btn.dataset.resolveNotif;
        const itemId = btn.dataset.resolveItem;

        setButtonLoading(btn, true, 'Đang cập nhật lịch trình...');

        try {
          const activeTrip = tripsService.getActiveTrip();
          const res = await notificationsService.resolveScheduleConflict({
            trip_id: activeTrip?.trip_id,
            notification_id: notifId,
            item_id: itemId,
            accept_alternative: true
          });

          notifications = res.notifications || notifications;
          statusNoticeText = res.summary || 'Đã cập nhật địa điểm thay thế vào lịch trình!';
          updateHeaderBadge(res.unread_count);
          renderPanel();
          showToast(statusNoticeText, 'success');

          // Phát sự kiện để itinerary.html & map.html cập nhật UI tức thì
          if (res.updated_trip) {
            document.dispatchEvent(
              new CustomEvent('tripwise:trip-updated', {
                detail: { trip: res.updated_trip, source: 'smart-notice', replacedItemId: res.replaced_item_id }
              })
            );
          }
        } catch (err) {
          setButtonLoading(btn, false);
          statusNoticeText = err?.message || 'Không thể đổi điểm đến lúc này.';
          showToast(statusNoticeText, 'error');
          renderPanel();
        }
      });
    });
  }

  async function refreshNotifications(showSkeleton = false) {
    loadErrorMsg = '';
    if (showSkeleton) {
      isLoadingNotifs = true;
      renderPanel();
    }
    try {
      const activeTrip = tripsService.getActiveTrip();
      const data = await notificationsService.fetchNotifications(activeTrip?.trip_id || '');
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
