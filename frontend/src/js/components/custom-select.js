/**
 * // Đường dẫn: frontend/src/js/components/custom-select.js
 * TripWise - Custom Maps-Style Dropdown Popup (Cho "Điểm xuất phát" & "Chuyến đi")
 * Giữ nguyên <select> gốc để không làm vỡ validation, ID hoặc sự kiện change hiện có.
 */

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

const PIN_ICON_SVG = `
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path>
    <circle cx="12" cy="10" r="3"></circle>
  </svg>
`;

const CHECK_ICON_SVG = `
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <polyline points="20 6 9 17 4 12"></polyline>
  </svg>
`;

const CHEVRON_SVG = `
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <polyline points="6 9 12 15 18 9"></polyline>
  </svg>
`;

let activeInstances = new Set();
let globalBound = false;

function bindGlobalClose() {
  if (globalBound) return;
  globalBound = true;
  document.addEventListener('click', (e) => {
    activeInstances.forEach((inst) => {
      if (!inst.isOpen()) return;
      if (inst.anchorEl.contains(e.target) || inst.triggerBtn.contains(e.target)) return;
      inst.close();
    });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    activeInstances.forEach((inst) => inst.close());
  });
}

export function enhanceSelectWithMapsDropdown(selectEl, options = {}) {
  if (!selectEl) return null;
  if (selectEl.__twCustomSelect) {
    selectEl.__twCustomSelect.refresh();
    return selectEl.__twCustomSelect;
  }

  bindGlobalClose();

  const parentBox = selectEl.parentElement;
  const anchorEl = options.anchorEl || parentBox;
  const placeholder = options.placeholder || 'Chọn mục';
  const defaultSubtitle = options.defaultSubtitle || '';
  const showLeadingIcon = options.showLeadingIcon !== false;

  selectEl.classList.add('tw-native-select-hidden');
  selectEl.tabIndex = -1;

  // Ẩn chevron cũ nếu container cha đã có icon mũi tên riêng để tránh trùng 2 mũi tên
  const oldChevron = parentBox?.querySelector('.hero-trip-select-chevron, .plan-chevron');
  if (oldChevron) oldChevron.style.display = 'none';

  const triggerBtn = document.createElement('button');
  triggerBtn.type = 'button';
  triggerBtn.className = `tw-select-trigger ${options.triggerClass || ''}`.trim();
  triggerBtn.setAttribute('aria-haspopup', 'listbox');
  triggerBtn.setAttribute('aria-expanded', 'false');
  triggerBtn.setAttribute('aria-label', selectEl.getAttribute('aria-label') || placeholder);
  triggerBtn.innerHTML = `
    <span class="tw-select-trigger-text"></span>
    <span class="tw-select-trigger-chevron">${CHEVRON_SVG}</span>
  `;

  parentBox.insertBefore(triggerBtn, selectEl);

  if (getComputedStyle(anchorEl).position === 'static') {
    anchorEl.style.position = 'relative';
  }

  const menuEl = document.createElement('div');
  menuEl.className = 'tw-select-dropdown-menu';
  menuEl.setAttribute('role', 'listbox');
  menuEl.setAttribute('aria-label', selectEl.getAttribute('aria-label') || placeholder);
  anchorEl.appendChild(menuEl);

  let open = false;

  function renderMenuItems() {
    const opts = Array.from(selectEl.options || []);
    const selectedOpt = opts[selectEl.selectedIndex] || opts[0];
    const triggerTextEl = triggerBtn.querySelector('.tw-select-trigger-text');
    if (triggerTextEl) {
      triggerTextEl.textContent = selectedOpt ? selectedOpt.textContent.trim() : placeholder;
    }

    if (opts.length === 0) {
      menuEl.innerHTML = `<div class="tw-select-empty">${escapeHtml(options.emptyText || 'Chưa có dữ liệu')}</div>`;
      return;
    }

    menuEl.innerHTML = opts
      .map((opt) => {
        const isActive = opt.value === selectEl.value;
        const title = opt.textContent.trim();
        const sub = opt.dataset.subtitle || defaultSubtitle || '';
        const badge = opt.dataset.badge || '';
        const badgeVariant = opt.dataset.badgeVariant || (isActive ? 'active' : 'muted');

        return `
          <button type="button" class="tw-select-option-item ${isActive ? 'active' : ''}" role="option" aria-selected="${isActive ? 'true' : 'false'}" data-value="${escapeHtml(opt.value)}">
            ${showLeadingIcon ? `<span class="tw-select-option-icon">${PIN_ICON_SVG}</span>` : ''}
            <span class="tw-select-option-details">
              <span class="tw-select-option-title">${escapeHtml(title)}</span>
              ${sub ? `<span class="tw-select-option-sub">${escapeHtml(sub)}</span>` : ''}
            </span>
            ${
              badge
                ? `<span class="tw-select-option-badge is-${escapeHtml(badgeVariant)}">${escapeHtml(badge)}</span>`
                : isActive
                  ? `<span class="tw-select-option-check">${CHECK_ICON_SVG}</span>`
                  : ''
            }
          </button>
        `;
      })
      .join('');

    menuEl.querySelectorAll('.tw-select-option-item').forEach((itemBtn) => {
      itemBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const val = itemBtn.dataset.value ?? '';
        const changed = selectEl.value !== val;
        selectEl.value = val;
        renderMenuItems();
        closeMenu();
        if (changed) {
          selectEl.dispatchEvent(new Event('change', { bubbles: true }));
        }
      });
    });
  }

  const anchorGroupEl = anchorEl.closest('.plan-field-group');

  function openMenu() {
    activeInstances.forEach((inst) => {
      if (inst !== instance) inst.close();
    });
    renderMenuItems();
    open = true;
    menuEl.classList.add('open');
    triggerBtn.classList.add('open');
    triggerBtn.setAttribute('aria-expanded', 'true');
    anchorEl.classList.add('tw-dropdown-anchor-open');
    anchorGroupEl?.classList.add('tw-dropdown-anchor-open');
  }

  function closeMenu() {
    if (!open) return;
    open = false;
    menuEl.classList.remove('open');
    triggerBtn.classList.remove('open');
    triggerBtn.setAttribute('aria-expanded', 'false');
    anchorEl.classList.remove('tw-dropdown-anchor-open');
    anchorGroupEl?.classList.remove('tw-dropdown-anchor-open');
  }

  triggerBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (open) closeMenu();
    else openMenu();
  });

  selectEl.addEventListener('change', () => {
    renderMenuItems();
  });

  const instance = {
    anchorEl,
    triggerBtn,
    isOpen: () => open,
    open: openMenu,
    close: closeMenu,
    refresh: renderMenuItems
  };

  activeInstances.add(instance);
  selectEl.__twCustomSelect = instance;
  renderMenuItems();
  return instance;
}
