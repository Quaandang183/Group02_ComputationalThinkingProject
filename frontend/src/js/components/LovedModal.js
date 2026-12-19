/**
 * // Đường dẫn: frontend/src/js/components/LovedModal.js
 * TripWise - Component Modal Danh sách Địa điểm yêu thích dùng chung
 * Tự động hòa nhập trực tiếp vào DOM Tree gốc (Zero-Breakage DOM Tree Replacement)
 */

class LovedModal extends HTMLElement {
  connectedCallback() {
    const template = document.createElement('template');
    template.innerHTML = `
      <div class="modal-backdrop-layer" id="modalLovedPlaces" role="dialog" aria-modal="true" aria-label="Địa điểm yêu thích">
        <div class="loved-places-dialog">
          <div class="loved-navy-hero">
            <div class="trip-hero-bg-clip" aria-hidden="true">
              <svg class="trip-hero-deco-waves" viewBox="0 0 393 170" fill="none" preserveAspectRatio="none" aria-hidden="true">
                <path d="M-20 34 C60 8, 145 58, 235 32 C310 8, 360 28, 415 44" stroke="rgba(246,200,143,0.18)" stroke-width="1.2"/>
                <path d="M-20 68 C75 40, 165 92, 265 64 C335 42, 380 64, 415 78" stroke="rgba(255,255,255,0.1)" stroke-width="1.1"/>
                <path d="M-15 112 C85 88, 195 124, 305 102 C355 92, 390 108, 415 116" stroke="rgba(246,200,143,0.16)" stroke-width="1.1" stroke-dasharray="3 4"/>
                <circle cx="332" cy="48" r="36" stroke="rgba(246,200,143,0.18)" stroke-width="1.2"/>
                <circle cx="332" cy="48" r="62" stroke="rgba(255,255,255,0.09)" stroke-width="1"/>
              </svg>
            </div>
            <div class="loved-navy-top-row">
              <div class="loved-navy-left">
                <button type="button" class="loved-navy-back-btn" id="btnCloseLovedPlaces" aria-label="Quay lại" title="Đóng">
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#162844" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M19 12H5"></path>
                    <path d="m12 19-7-7 7-7"></path>
                  </svg>
                </button>
                <h2 class="loved-navy-title">Địa điểm yêu thích</h2>
              </div>
              <div class="loved-navy-count-pill">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="#FFFFFF" aria-hidden="true">
                  <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>
                </svg>
                <span class="loved-header-count">4</span>
              </div>
            </div>

            <div class="loved-filters-row">
              <button type="button" class="btn-loved-filter active" data-filter="all">Tất cả</button>
              <button type="button" class="btn-loved-filter" data-filter="food">Ẩm thực</button>
              <button type="button" class="btn-loved-filter" data-filter="cafe">Cà phê</button>
              <button type="button" class="btn-loved-filter" data-filter="nature">Thiên nhiên</button>
            </div>
          </div>

          <div class="loved-cards-grid" id="lovedCardsGrid">
            <div class="loved-card-item" data-category="food">
              <div class="loved-photo-wrap">
                <img src="../../images/destinations/lau_ga_la_e.png" alt="Lẩu gà lá é Tao Ngộ">
                <button type="button" class="btn-loved-heart-badge" title="Bỏ yêu thích">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="#E63946"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>
                </button>
                <span class="loved-rating-badge">
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="#F59E0B"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                  <span>4.7</span>
                </span>
              </div>
              <div class="loved-card-body">
                <div class="loved-card-top-meta">
                  <div class="loved-card-title">Lẩu gà lá é Tao Ngộ</div>
                  <div class="loved-meta-row">
                    <span class="loved-cat-chip">Ẩm thực</span>
                    <span class="loved-meta-price">~150.000đ</span>
                  </div>
                </div>
                <a href="../trip/edit_plan.html?tab=manual" class="loved-add-link">Thêm vào lịch trình →</a>
              </div>
            </div>

            <div class="loved-card-item" data-category="cafe">
              <div class="loved-photo-wrap">
                <img src="../../images/destinations/place_camp.png" alt="Tiệm Cà Phê Túi Mơ To">
                <button type="button" class="btn-loved-heart-badge" title="Bỏ yêu thích">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="#E63946"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>
                </button>
                <span class="loved-rating-badge">
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="#F59E0B"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                  <span>4.8</span>
                </span>
              </div>
              <div class="loved-card-body">
                <div class="loved-card-top-meta">
                  <div class="loved-card-title">Tiệm Cà Phê Túi Mơ To</div>
                  <div class="loved-meta-row">
                    <span class="loved-cat-chip">Cà phê</span>
                    <span class="loved-meta-price">Chờ ~25p</span>
                  </div>
                </div>
                <div class="loved-warn-pill">
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><line x1="2" y1="2" x2="22" y2="22"></line><path d="M8.5 16.5a5 5 0 0 1 7 0"></path><path d="M2 8.82a15 15 0 0 1 4.17-2.65"></path><path d="M10.66 5c4.01-.36 8.14.9 11.34 3.76"></path><line x1="12" y1="20" x2="12.01" y2="20"></line></svg>
                  <span>Sóng yếu • Tiền mặt</span>
                </div>
              </div>
            </div>

            <div class="loved-card-item" data-category="nature">
              <div class="loved-photo-wrap">
                <img src="../../images/destinations/dinh_iii_bao_dai.png" alt="Dinh III Bảo Đại">
                <button type="button" class="btn-loved-heart-badge" title="Bỏ yêu thích">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="#E63946"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>
                </button>
                <span class="loved-rating-badge">
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="#F59E0B"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                  <span>4.6</span>
                </span>
              </div>
              <div class="loved-card-body">
                <div class="loved-card-top-meta">
                  <div class="loved-card-title">Dinh III Bảo Đại</div>
                  <div class="loved-meta-row">
                    <span class="loved-cat-chip">Di tích</span>
                    <span class="loved-meta-price">40.000đ</span>
                  </div>
                </div>
                <a href="../trip/edit_plan.html?tab=manual" class="loved-add-link">Thêm vào lịch trình →</a>
              </div>
            </div>

            <div class="loved-card-item" data-category="food">
              <div class="loved-photo-wrap">
                <img src="../../images/destinations/place_waterfall.png" alt="Bánh Căn Lệ">
                <button type="button" class="btn-loved-heart-badge" title="Bỏ yêu thích">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="#E63946"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>
                </button>
                <span class="loved-rating-badge">
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="#F59E0B"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                  <span>4.8</span>
                </span>
              </div>
              <div class="loved-card-body">
                <div class="loved-card-top-meta">
                  <div class="loved-card-title">Bánh Căn Lệ</div>
                  <div class="loved-meta-row">
                    <span class="loved-cat-chip">Ẩm thực</span>
                    <span class="loved-meta-price">~40.000đ</span>
                  </div>
                </div>
                <a href="../trip/edit_plan.html?tab=manual" class="loved-add-link">Thêm vào lịch trình →</a>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;

    const modalNode = template.content.firstElementChild;
    // Tự giải phóng wrapper custom element, đưa modal trực tiếp thành con của .app-container
    this.replaceWith(modalNode);

    // Kích hoạt logic chức năng modal
    this.initLogic(modalNode);
  }

  initLogic(modalLoved) {
    const btnClose = modalLoved.querySelector('#btnCloseLovedPlaces');

    const openModal = () => {
      modalLoved.classList.add('active');
    };

    const closeModal = () => {
      modalLoved.classList.remove('active');
    };

    window.openLovedModal = openModal;
    window.closeLovedModal = closeModal;

    window.addEventListener('open-loved-modal', openModal);
    window.addEventListener('close-loved-modal', closeModal);

    if (btnClose) {
      btnClose.addEventListener('click', closeModal);
    }

    modalLoved.addEventListener('click', (e) => {
      if (e.target === modalLoved) closeModal();
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && modalLoved.classList.contains('active')) {
        closeModal();
      }
    });

    const filterButtons = modalLoved.querySelectorAll('.btn-loved-filter');
    const cards = modalLoved.querySelectorAll('#lovedCardsGrid .loved-card-item');

    filterButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        filterButtons.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const filter = btn.getAttribute('data-filter');
        cards.forEach(card => {
          if (filter === 'all' || card.getAttribute('data-category') === filter) {
            card.style.display = 'flex';
          } else {
            card.style.display = 'none';
          }
        });
      });
    });

    const heartBadges = modalLoved.querySelectorAll('.btn-loved-heart-badge');
    heartBadges.forEach(badge => {
      badge.addEventListener('click', (e) => {
        e.stopPropagation();
        const card = badge.closest('.loved-card-item');
        if (card) {
          card.style.opacity = '0.5';
          setTimeout(() => {
            card.style.display = 'none';
          }, 200);
        }
      });
    });
  }
}

if (!customElements.get('loved-modal')) {
  customElements.define('loved-modal', LovedModal);
}
