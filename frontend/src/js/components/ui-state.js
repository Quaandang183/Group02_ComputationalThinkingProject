/**
 * // Đường dẫn: frontend/src/js/components/ui-state.js
 * TripWise - Shared Interactive UI State Component
 * Chuẩn hóa toàn bộ trạng thái: Loading (Skeleton/Spinner), Empty, Error + Retry,
 * Toast, Button Loading Lock, Offline/Online Banner & Mobile Keyboard Overlap Guard.
 */

import { escapeHtml, sanitizeImageUrl } from '../core/auth-storage.js';
import { lovedPlacesService, LOVED_PLACES_STORAGE_KEY } from '../services/loved-places.service.js';
import { initNativeDeepLinkBridge } from '../native/capacitor-bridge.js';

export { escapeHtml, sanitizeImageUrl };

const ICONS = {
  compass:
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>',
  search:
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>',
  bell:
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>',
  wallet:
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/></svg>',
  mapPin:
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/></svg>',
  alert:
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
  refresh:
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>',
  info:
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
  success:
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
  warning:
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
  error:
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>'
};

/**
 * Hiển thị trạng thái Loading (hỗ trợ cả Skeleton List và Spinner Card) trong container.
 * @param {HTMLElement | null} container
 * @param {string | { message?: string, variant?: 'skeleton' | 'spinner', count?: number }} messageOrOptions
 */
export function renderLoadingState(container, messageOrOptions = 'Đang tải dữ liệu...') {
  if (!container) return;

  const opts =
    typeof messageOrOptions === 'string'
      ? { message: messageOrOptions, variant: 'skeleton', count: 3 }
      : {
          message: messageOrOptions?.message || 'Đang tải dữ liệu...',
          variant: messageOrOptions?.variant || 'skeleton',
          count: Math.max(1, Math.min(Number(messageOrOptions?.count) || 3, 6))
        };

  container.setAttribute('aria-busy', 'true');

  if (opts.variant === 'spinner') {
    container.innerHTML = `
      <div class="tw-ui-loading" role="status" aria-live="polite" data-ui-state="loading">
        <div class="tw-ui-spinner-card">
          <span class="tw-spinner-ring" aria-hidden="true"></span>
          <div class="tw-ui-loading-caption">${escapeHtml(opts.message)}</div>
        </div>
      </div>
    `;
    return;
  }

  const cards = Array.from({ length: opts.count })
    .map(
      () => `
      <div class="tw-skeleton-card" aria-hidden="true">
        <div class="tw-skeleton-thumb"></div>
        <div class="tw-skeleton-body">
          <div class="tw-skeleton-line h-lg w-65"></div>
          <div class="tw-skeleton-line w-85"></div>
          <div class="tw-skeleton-line w-40"></div>
        </div>
      </div>
    `
    )
    .join('');

  container.innerHTML = `
    <div class="tw-ui-loading" role="status" aria-live="polite" data-ui-state="loading">
      <div class="tw-ui-loading-caption">
        <span class="tw-spinner-ring is-sm" aria-hidden="true"></span>
        <span>${escapeHtml(opts.message)}</span>
      </div>
      <div class="tw-skeleton-list">${cards}</div>
    </div>
  `;
}

/**
 * Xóa đánh dấu aria-busy trên container sau khi tải xong.
 * @param {HTMLElement | null} container
 */
export function clearLoadingState(container) {
  if (!container) return;
  container.removeAttribute('aria-busy');
}

/**
 * Hiển thị Empty State thân thiện kèm icon, mô tả và nút hành động.
 * @param {HTMLElement | null} container
 * @param {{ title?: string, description?: string, icon?: string, actionLabel?: string, onAction?: Function, secondaryLabel?: string, onSecondaryAction?: Function, compact?: boolean }} config
 */
export function renderEmptyState(container, config = {}) {
  if (!container) return;
  clearLoadingState(container);

  const {
    title = 'Chưa có dữ liệu',
    description = 'Hãy bắt đầu tạo mới hoặc điều chỉnh bộ lọc để khám phá thêm.',
    icon = 'compass',
    actionLabel = '',
    onAction = null,
    secondaryLabel = '',
    onSecondaryAction = null,
    compact = false
  } = config;

  const iconSvg = ICONS[icon] || ICONS.compass;

  container.innerHTML = `
    <div class="tw-ui-empty ${compact ? 'is-compact' : ''}" role="status" data-ui-state="empty">
      <div class="tw-ui-state-icon" aria-hidden="true">${iconSvg}</div>
      <h3 class="tw-ui-state-title">${escapeHtml(title)}</h3>
      ${description ? `<p class="tw-ui-state-desc">${escapeHtml(description)}</p>` : ''}
      ${
        actionLabel || secondaryLabel
          ? `
        <div class="tw-ui-state-actions">
          ${actionLabel ? `<button type="button" class="tw-ui-btn-primary" data-empty-primary>${escapeHtml(actionLabel)}</button>` : ''}
          ${secondaryLabel ? `<button type="button" class="tw-ui-btn-secondary" data-empty-secondary>${escapeHtml(secondaryLabel)}</button>` : ''}
        </div>
      `
          : ''
      }
    </div>
  `;

  const primaryBtn = container.querySelector('[data-empty-primary]');
  if (primaryBtn && typeof onAction === 'function') {
    primaryBtn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      onAction(e);
    });
  }

  const secondaryBtn = container.querySelector('[data-empty-secondary]');
  if (secondaryBtn && typeof onSecondaryAction === 'function') {
    secondaryBtn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      onSecondaryAction(e);
    });
  }
}

/**
 * Hiển thị Error State tiếng Việt dễ hiểu kèm nút "Thử lại" (Retry).
 * @param {HTMLElement | null} container
 * @param {{ title?: string, message?: string, retryLabel?: string, onRetry?: Function, compact?: boolean }} config
 */
export function renderErrorState(container, config = {}) {
  if (!container) return;
  clearLoadingState(container);

  const {
    title = 'Không thể tải dữ liệu',
    message = 'Đã xảy ra sự cố kết nối hoặc máy chủ phản hồi chậm. Vui lòng thử lại.',
    retryLabel = 'Thử lại',
    onRetry = null,
    compact = false
  } = config;

  container.innerHTML = `
    <div class="tw-ui-error ${compact ? 'is-compact' : ''}" role="alert" data-ui-state="error">
      <div class="tw-ui-error-icon" aria-hidden="true">${ICONS.alert}</div>
      <h3 class="tw-ui-error-title">${escapeHtml(title)}</h3>
      <p class="tw-ui-error-msg">${escapeHtml(message)}</p>
      ${
        typeof onRetry === 'function'
          ? `
        <button type="button" class="tw-ui-btn-retry" data-error-retry>
          ${ICONS.refresh}
          <span>${escapeHtml(retryLabel)}</span>
        </button>
      `
          : ''
      }
    </div>
  `;

  const retryBtn = container.querySelector('[data-error-retry]');
  if (retryBtn && typeof onRetry === 'function') {
    retryBtn.addEventListener('click', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      setButtonLoading(retryBtn, true, 'Đang thử lại...');
      try {
        await onRetry(e);
      } catch {
        setButtonLoading(retryBtn, false);
      }
    });
  }
}

/**
 * Hiển thị thông báo Toast nổi gọn gàng (tự động đóng & không gây tràn ngang).
 * @param {string} message
 * @param {'info' | 'success' | 'warning' | 'error'} type
 * @param {number} durationMs
 */
export function showToast(message, type = 'info', durationMs = 3200) {
  if (typeof document === 'undefined' || !message) return;

  const validType = ['info', 'success', 'warning', 'error'].includes(type) ? type : 'info';

  let container = document.getElementById('twGlobalToastContainer');
  if (!container) {
    container = document.createElement('div');
    container.id = 'twGlobalToastContainer';
    container.className = 'tw-toast-container';
    container.setAttribute('aria-live', 'polite');
    document.body.appendChild(container);
  }

  // Giới hạn tối đa 2 toast hiển thị cùng lúc trên màn hình nhỏ
  while (container.children.length >= 2) {
    container.firstElementChild?.remove();
  }

  const toast = document.createElement('div');
  toast.className = `tw-toast is-${validType}`;
  toast.setAttribute('role', validType === 'error' ? 'alert' : 'status');
  toast.innerHTML = `
    <span class="tw-toast-icon" aria-hidden="true">${ICONS[validType] || ICONS.info}</span>
    <span class="tw-toast-msg">${escapeHtml(message)}</span>
  `;

  const dismiss = () => {
    toast.classList.remove('is-show');
    setTimeout(() => toast.remove(), 220);
  };

  toast.addEventListener('click', dismiss);
  container.appendChild(toast);

  requestAnimationFrame(() => {
    toast.classList.add('is-show');
  });

  if (durationMs > 0) {
    setTimeout(dismiss, durationMs);
  }
}

/**
 * Khóa/Mở nút Submit trong quá trình gọi API (chống bấm đúp + aria-busy="true").
 * Hoạt động an toàn với cả <button> lẫn <a> CTA.
 * @param {HTMLElement | null} buttonEl
 * @param {boolean} isLoading
 * @param {string} loadingText
 */
export function setButtonLoading(buttonEl, isLoading, loadingText = 'Đang xử lý...') {
  if (!buttonEl) return;

  if (isLoading) {
    if (buttonEl.dataset.twLoadingActive !== 'true') {
      buttonEl.dataset.twOrigHtml = buttonEl.innerHTML;
      buttonEl.dataset.twLoadingActive = 'true';
    }
    buttonEl.setAttribute('aria-busy', 'true');
    buttonEl.setAttribute('aria-disabled', 'true');
    buttonEl.classList.add('tw-btn-is-loading');
    if ('disabled' in buttonEl) {
      buttonEl.disabled = true;
    }
    buttonEl.innerHTML = `<span class="tw-btn-spinner" aria-hidden="true"></span><span>${escapeHtml(loadingText)}</span>`;
  } else {
    buttonEl.removeAttribute('aria-busy');
    buttonEl.removeAttribute('aria-disabled');
    buttonEl.classList.remove('tw-btn-is-loading');
    if ('disabled' in buttonEl) {
      buttonEl.disabled = false;
    }
    if (buttonEl.dataset.twLoadingActive === 'true' && typeof buttonEl.dataset.twOrigHtml === 'string') {
      buttonEl.innerHTML = buttonEl.dataset.twOrigHtml;
      delete buttonEl.dataset.twOrigHtml;
      delete buttonEl.dataset.twLoadingActive;
    }
  }
}

function isEditableFormControl(el) {
  if (!el || !(el instanceof HTMLElement)) return false;
  if (el.isContentEditable) return true;
  const tag = el.tagName.toLowerCase();
  if (tag === 'textarea' || tag === 'select') return true;
  if (tag === 'input') {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    return !['checkbox', 'radio', 'button', 'submit', 'reset', 'hidden', 'file', 'range'].includes(type);
  }
  return false;
}

function ensureOfflineBanner() {
  let banner = document.getElementById('twOfflineBanner');
  if (banner) return banner;

  banner = document.createElement('div');
  banner.id = 'twOfflineBanner';
  banner.className = 'tw-offline-banner';
  banner.setAttribute('role', 'status');
  banner.setAttribute('aria-live', 'polite');
  banner.innerHTML = `
    <span class="tw-offline-dot" aria-hidden="true"></span>
    <span class="tw-offline-text">Bạn đang ngoại tuyến — đang dùng dữ liệu đã lưu</span>
  `;
  document.body.appendChild(banner);
  return banner;
}

function syncLovedModalFromStore() {
  const modalLoved = document.getElementById('modalLovedPlaces');
  const lovedGrid = document.getElementById('lovedCardsGrid');
  if (!modalLoved || !lovedGrid) return;

  const allPlaces = lovedPlacesService.getAll();
  const activeFilterBtn = modalLoved.querySelector('.btn-loved-filter.active');
  const activeFilter = activeFilterBtn?.getAttribute('data-filter') || 'all';
  const visiblePlaces = lovedPlacesService.filterAndSearch(allPlaces, { category: activeFilter });

  modalLoved.querySelectorAll('.loved-header-count').forEach((countEl) => {
    countEl.textContent = String(allPlaces.length);
  });

  if (visiblePlaces.length === 0) {
    renderEmptyState(lovedGrid, {
      title: 'Chưa có địa điểm yêu thích',
      description: 'Hãy khám phá thêm các điểm đến văn hóa & ẩm thực để lưu lại cho chuyến đi của bạn.',
      icon: 'compass',
      compact: true
    });
    return;
  }

  lovedGrid.innerHTML = lovedPlacesService.buildCardsHtml(visiblePlaces);
}

function bindLovedPlacesHeartButtons() {
  const modalLoved = document.getElementById('modalLovedPlaces');
  const lovedGrid = document.getElementById('lovedCardsGrid');
  if (!modalLoved || !lovedGrid || lovedGrid.dataset.twLovedBound === 'true') return;
  lovedGrid.dataset.twLovedBound = 'true';

  syncLovedModalFromStore();

  modalLoved.querySelectorAll('.btn-loved-filter').forEach((btn) => {
    btn.addEventListener('click', () => {
      modalLoved.querySelectorAll('.btn-loved-filter').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      syncLovedModalFromStore();
    });
  });

  lovedGrid.addEventListener('click', (e) => {
    const badge = e.target.closest('.btn-loved-heart-badge');
    if (!badge) return;
    e.stopPropagation();
    const card = badge.closest('.loved-card-item');
    if (!card || card.dataset.twRemoving === 'true') return;
    card.dataset.twRemoving = 'true';
    const placeId = badge.dataset.lovedId || card.dataset.lovedId || '';
    const placeName = card.querySelector('.loved-card-title')?.textContent?.trim() || 'địa điểm';
    card.style.opacity = '0.3';

    setTimeout(() => {
      lovedPlacesService.remove(placeId || placeName);
      syncLovedModalFromStore();
      showToast(`Đã bỏ "${placeName}" khỏi danh sách yêu thích.`, 'info', 2200);
    }, 180);
  });

  window.addEventListener('tripwise:loved-updated', syncLovedModalFromStore);
  window.addEventListener('storage', (e) => {
    if (e.key === LOVED_PLACES_STORAGE_KEY) {
      syncLovedModalFromStore();
    }
  });
}

let globalGuardInitialized = false;

/**
 * Khởi tạo lớp bảo vệ toàn cục:
 * 1. Theo dõi sự kiện online/offline -> hiển thị banner ngoại tuyến gọn nhẹ.
 * 2. Theo dõi focusin / visualViewport trên mobile -> tự cuộn input/textarea vào giữa vùng nhìn thấy.
 * 3. Đồng bộ nút tim trong #modalLovedPlaces (tránh nút chết trên home/itinerary/budget).
 */
export function initGlobalNetworkAndKeyboardGuard() {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (globalGuardInitialized) return;
  globalGuardInitialized = true;

  const setup = () => {
    const banner = ensureOfflineBanner();
    let wasOffline = navigator.onLine === false;

    const syncOnlineStatus = (notifyReconnected = false, forcedOffline = null) => {
      const offline = typeof forcedOffline === 'boolean' ? forcedOffline : navigator.onLine === false;
      banner.classList.toggle('is-visible', offline);
      banner.setAttribute('aria-hidden', offline ? 'false' : 'true');
      document.documentElement.dataset.networkStatus = offline ? 'offline' : 'online';

      if (offline) {
        wasOffline = true;
      } else if (wasOffline && notifyReconnected) {
        wasOffline = false;
        showToast('Đã kết nối mạng trở lại.', 'success', 2600);
      }
    };

    window.addEventListener('offline', () => syncOnlineStatus(false, true));
    window.addEventListener('online', () => syncOnlineStatus(true, false));
    syncOnlineStatus(false);

    // Mobile / Android Virtual Keyboard Overlap Guard
    let activeInput = null;
    let scrollTimer = null;

    const centerActiveInput = (el) => {
      if (!el || !document.contains(el)) return;
      try {
        el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
      } catch {
        try {
          el.scrollIntoView(true);
        } catch {
          // Ignore unsupported browser
        }
      }
    };

    document.addEventListener('focusin', (e) => {
      const target = e.target;
      if (!isEditableFormControl(target)) return;
      activeInput = target;
      document.body.classList.add('tw-keyboard-open');

      if (scrollTimer) clearTimeout(scrollTimer);
      scrollTimer = setTimeout(() => {
        if (document.activeElement === target) {
          centerActiveInput(target);
        }
      }, 180);
    });

    document.addEventListener('focusout', () => {
      setTimeout(() => {
        if (!isEditableFormControl(document.activeElement)) {
          activeInput = null;
          document.body.classList.remove('tw-keyboard-open');
        }
      }, 120);
    });

    if (window.visualViewport) {
      let lastHeight = window.visualViewport.height;
      window.visualViewport.addEventListener('resize', () => {
        const nextHeight = window.visualViewport.height;
        const keyboardShrankViewport = nextHeight < lastHeight - 90;
        lastHeight = nextHeight;
        if (keyboardShrankViewport && activeInput && document.activeElement === activeInput) {
          centerActiveInput(activeInput);
        }
      });
    }

    // Bind loved modal heart buttons cleanly
    bindLovedPlacesHeartButtons();
    initNativeDeepLinkBridge();

    // Expose safe QA handle
    window.__TRIPWISE_UI_STATE__ = {
      renderLoadingState,
      clearLoadingState,
      renderEmptyState,
      renderErrorState,
      showToast,
      setButtonLoading,
      syncOnlineStatus
    };
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', setup, { once: true });
  } else {
    setup();
  }
}

// Tự động kích hoạt khi module được import trên trình duyệt
if (typeof window !== 'undefined' && typeof document !== 'undefined') {
  initGlobalNetworkAndKeyboardGuard();
}
