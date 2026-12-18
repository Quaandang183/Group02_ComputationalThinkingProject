/**
 * // Đường dẫn: frontend/src/js/components/BottomBar.js
 * TripWise - Component Bottom Navigation Bar dùng chung
 * Tự động hòa nhập trực tiếp vào DOM Tree gốc (Zero-Breakage DOM Tree Replacement)
 */

class AppBottomBar extends HTMLElement {
  connectedCallback() {
    const path = window.location.pathname.toLowerCase();
    let activeTab = this.getAttribute('active');
    if (!activeTab) {
      if (path.includes('budget.html') || path.includes('spending.html')) {
        activeTab = 'budget';
      } else if (path.includes('itinerary.html') || path.includes('suggestion.html') || path.includes('edit_plan.html')) {
        activeTab = 'itinerary';
      } else if (path.includes('map.html')) {
        activeTab = 'map';
      } else if (path.includes('profile.html') || path.includes('delete_account.html')) {
        activeTab = 'profile';
      } else {
        activeTab = 'home';
      }
    }

    const inTrip = path.includes('/trip/');
    const inAccount = path.includes('/account/');
    const inFinance = path.includes('/finance/');

    const homeHref = inTrip ? 'home.html' : '../trip/home.html';
    const itineraryHref = inTrip ? 'itinerary.html' : '../trip/itinerary.html';
    const planHref = inTrip ? 'plan.html' : '../trip/plan.html';
    const mapHref = inTrip ? 'map.html' : '../trip/map.html';
    const profileHref = inAccount ? 'profile.html' : '../account/profile.html';

    const template = document.createElement('template');
    template.innerHTML = `
      <nav class="bottom-nav-static-container" aria-label="Điều hướng chính">
        <a href="${homeHref}" class="dock-btn-row ${activeTab === 'home' ? 'active' : ''}" data-tab="home" title="Trang chủ" aria-label="Đi tới Trang chủ">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M3 10.5 12 3l9 7.5"></path>
            <path d="M5 9.5V20a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1V9.5"></path>
          </svg>
          <span>Trang chủ</span>
        </a>

        <a href="${itineraryHref}" class="dock-btn-row ${activeTab === 'itinerary' || activeTab === 'budget' ? 'active' : ''}" data-tab="itinerary" title="Lịch trình" aria-label="Đi tới Lịch trình">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="3" y="4" width="18" height="18" rx="2"></rect>
            <path d="M16 2v4M8 2v4M3 10h18"></path>
          </svg>
          <span>Lịch trình</span>
        </a>

        <a href="${planHref}" class="dock-fab-slot ${activeTab === 'plan' ? 'active' : ''}" id="btnBottomNavFab" data-tab="plan" title="Chuyến đi mới" aria-label="Lập kế hoạch chuyến đi mới">
          <span class="dock-fab-btn" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 5v14M5 12h14"></path>
            </svg>
          </span>
          <span class="dock-fab-label">Chuyến đi mới</span>
        </a>

        <a href="${mapHref}" id="navMapLink" class="dock-btn-row ${activeTab === 'map' ? 'active' : ''}" data-tab="map" title="Bản đồ" aria-label="Đi tới Bản đồ">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <polygon points="3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21"></polygon>
            <line x1="9" y1="3" x2="9" y2="18"></line>
            <line x1="15" y1="6" x2="15" y2="21"></line>
          </svg>
          <span>Bản đồ</span>
        </a>

        <a href="${profileHref}" class="dock-btn-row ${activeTab === 'profile' ? 'active' : ''}" data-tab="profile" title="Cá nhân" aria-label="Đi tới Cá nhân">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
            <circle cx="12" cy="7" r="4"></circle>
          </svg>
          <span>Cá nhân</span>
        </a>
      </nav>
    `;

    const navNode = template.content.firstElementChild;

    // Tự giải phóng wrapper custom element, đưa <nav> trực tiếp thành con của .app-container
    this.replaceWith(navNode);
  }
}

if (!customElements.get('app-bottom-bar')) {
  customElements.define('app-bottom-bar', AppBottomBar);
}
