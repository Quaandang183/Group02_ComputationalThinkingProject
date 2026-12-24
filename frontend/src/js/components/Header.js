/**
 * // Đường dẫn: frontend/src/js/components/Header.js
 * TripWise - Component Header & Dropdown Thông báo dùng chung
 * Tự động hòa nhập trực tiếp vào DOM Tree gốc (Zero-Breakage DOM Tree Replacement)
 */

class AppHeader extends HTMLElement {
  connectedCallback() {
    const variant = this.getAttribute('variant') || 'default';
    const avatarSrc = this.getAttribute('avatar-src') || '../../images/avatars/avatar.png';
    const travelerName = this.getAttribute('traveler-name') || 'Linh Nguyễn';
    const unreadCount = this.getAttribute('unread-count') || '0';
    const hasUnread = Number(unreadCount) > 0;

    const path = window.location.pathname.toLowerCase();
    const inAccount = path.includes('/account/');
    const profileUrl = inAccount ? 'profile.html' : '../account/profile.html';

    const template = document.createElement('template');

    if (variant === 'profile') {
      template.innerHTML = `
        <div class="profile-top-bar">
          <button type="button" class="btn-header-round" id="btnOpenNotification" title="Xem thông báo" aria-label="Xem thông báo">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path>
              <path d="M13.73 21a2 2 0 0 1-3.46 0"></path>
            </svg>
            <span class="notif-badge-pill" style="${hasUnread ? '' : 'display: none;'}">${unreadCount}</span>
          </button>
        </div>
        ${this.getDropdownHTML()}
      `;
    } else {
      template.innerHTML = `
        <header class="traveler-header">
          <div class="traveler-left">
            <a href="${profileUrl}" class="avatar-ring" title="Xem hồ sơ cá nhân" aria-label="Xem hồ sơ cá nhân">
              <img src="${avatarSrc}" alt="${travelerName}">
            </a>
            <div class="greeting-block">
              <span class="welcome-msg">Xin chào,</span>
              <span class="traveler-name">${travelerName}</span>
            </div>
          </div>
          <div class="traveler-actions">
            <button type="button" class="btn-header-round" id="btnOpenNotification" title="Xem thông báo" aria-label="Xem thông báo">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path>
                <path d="M13.73 21a2 2 0 0 1-3.46 0"></path>
              </svg>
              <span class="notif-badge-pill" style="${hasUnread ? '' : 'display: none;'}">${unreadCount}</span>
            </button>
            <button type="button" class="btn-header-round" id="btnOpenHeaderLoved" title="Địa điểm yêu thích" aria-label="Địa điểm yêu thích">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"></path>
              </svg>
            </button>
          </div>
        </header>
        ${this.getDropdownHTML()}
      `;
    }

    const content = template.content;
    const headerNode = content.firstElementChild;
    const dropdownNode = content.querySelector('.notification-dropdown-panel');

    // Tự giải phóng wrapper custom element, đưa các node trực tiếp thành con của .app-container
    this.replaceWith(headerNode, dropdownNode);

    // Kích hoạt logic chức năng chuông thông báo & dropdown
    this.initLogic(headerNode, dropdownNode);

    // Thông báo cho Smart Notice controller (notice.js) gắn dữ liệu động & badge chưa đọc
    document.dispatchEvent(new CustomEvent('tripwise:header-mounted', { detail: { headerNode, dropdownNode } }));
  }

  getDropdownHTML() {
    return `
      <div class="notification-dropdown-panel" id="notificationDropdownPanel" role="dialog" aria-label="Bảng thông báo"></div>
    `;
  }

  initLogic(headerNode, dropdownNode) {
    const btnOpenNotif = headerNode ? headerNode.querySelector('#btnOpenNotification') : document.getElementById('btnOpenNotification');
    const notifPanel = dropdownNode || document.getElementById('notificationDropdownPanel');
    const btnLoved = headerNode ? headerNode.querySelector('#btnOpenHeaderLoved') : document.getElementById('btnOpenHeaderLoved');

    if (btnOpenNotif && notifPanel) {
      btnOpenNotif.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = notifPanel.classList.toggle('open');
        btnOpenNotif.classList.toggle('active', isOpen);
      });

      document.addEventListener('click', (e) => {
        if (!notifPanel.contains(e.target) && !btnOpenNotif.contains(e.target)) {
          notifPanel.classList.remove('open');
          btnOpenNotif.classList.remove('active');
        }
      });

      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && notifPanel.classList.contains('open')) {
          notifPanel.classList.remove('open');
          btnOpenNotif.classList.remove('active');
        }
      });
    }

    if (btnLoved) {
      btnLoved.addEventListener('click', (e) => {
        e.preventDefault();
        const modalLoved = document.getElementById('modalLovedPlaces');
        if (modalLoved) {
          modalLoved.classList.add('active');
        }
        window.dispatchEvent(new CustomEvent('open-loved-modal'));
      });
    }
  }
}

if (!customElements.get('app-header')) {
  customElements.define('app-header', AppHeader);
}
