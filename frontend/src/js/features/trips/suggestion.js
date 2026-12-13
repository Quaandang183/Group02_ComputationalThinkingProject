/**
 * // Đường dẫn: frontend/src/js/features/trips/suggestion.js
 * TripWise - Cultural Explore & Alternative Suggestion Controller (src/screens/trip/suggestion.html)
 * Nạp địa điểm từ GET /api/v1/culture/explore (MOCK_EXPLORE_PLACES), tìm kiếm theo tên,
 * lọc 5 danh mục và thêm / thay thế trực tiếp vào ngày tương ứng của lịch trình.
 */

import { tripsService } from '../../services/trips.service.js';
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

const FALLBACK_IMAGE = '../../images/destinations/dest_dalat.png';

const CATEGORIES = [
  { key: 'ALL', label: 'Tất cả' },
  { key: 'culture', label: 'Văn hóa - Lịch sử' },
  { key: 'food', label: 'Ẩm thực' },
  { key: 'shopping_cafe', label: 'Cà phê chill' },
  { key: 'nature', label: 'Thiên nhiên' }
];

const CATEGORY_LABELS = {
  culture: 'Văn hóa - Lịch sử',
  food: 'Ẩm thực bản địa',
  shopping_cafe: 'Cà phê chill',
  nature: 'Thiên nhiên',
  tickets: 'Tham quan'
};

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatVnd(amount) {
  const num = Math.round(Number(amount) || 0);
  return num > 0 ? `${num.toLocaleString('vi-VN')} đ` : 'Miễn phí';
}

function initSuggestionPage() {
  initGlobalNetworkAndKeyboardGuard();
  const backBtn = document.getElementById('btnSuggestionBack');
  const titleEl = document.getElementById('suggestionPageTitle');
  const contextTitleEl = document.getElementById('suggestionContextTitle');
  const contextSubEl = document.getElementById('suggestionContextSub');
  const searchInput = document.getElementById('exploreSearchInput');
  const categoryPillsEl = document.getElementById('exploreCategoryPills');
  const listWrapEl = document.getElementById('explorePlacesList');
  const feedbackEl = document.getElementById('exploreFeedbackBanner');
  const statusLabelEl = document.getElementById('statusLabel');
  const statusTimeEl = document.getElementById('statusTime');
  const btnApplyFooter = document.getElementById('btnApplyAlternative');
  const navItineraryLink = document.getElementById('suggestionNavItineraryLink');

  const params = new URLSearchParams(window.location.search);
  const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
  const tripId = params.get('trip_id') || active?.trip_id || MOCK_APPLIED_TRIP_ACTIVE.trip_id;
  const targetDay = parseInt(params.get('day') || '1', 10) || 1;
  const replaceItemId = params.get('replace_item_id') || '';
  const returnTo = params.get('return_to') || (replaceItemId ? 'edit_plan' : 'itinerary');
  const isReplaceMode = Boolean(replaceItemId);

  let selectedCategory = 'ALL';
  let searchQuery = params.get('query') || '';
  if (searchInput && searchQuery) {
    searchInput.value = searchQuery;
  }
  let places = [];
  let selectedPlaceId = '';
  let isSubmitting = false;

  if (titleEl) {
    titleEl.textContent = isReplaceMode ? 'Chọn điểm thay thế' : 'Khám phá văn hóa';
  }
  if (contextTitleEl) {
    contextTitleEl.textContent = isReplaceMode
      ? `Thay thế điểm dừng trong Ngày ${targetDay}`
      : `Khám phá & Thêm điểm vào Ngày ${targetDay}`;
  }
  if (contextSubEl) {
    contextSubEl.textContent = `Điểm đến bản địa đặc sắc tại ${active?.destination || 'Đà Lạt, Lâm Đồng'}`;
  }
  if (backBtn) {
    backBtn.href =
      returnTo === 'edit_plan'
        ? `edit_plan.html?trip_id=${encodeURIComponent(tripId)}&tab=manual&day=${targetDay}`
        : `itinerary.html?trip_id=${encodeURIComponent(tripId)}`;
  }
  if (navItineraryLink) {
    navItineraryLink.href = `itinerary.html?trip_id=${encodeURIComponent(tripId)}`;
  }

  function showFeedback(message, variant = 'error') {
    if (!feedbackEl) return;
    if (!message) {
      feedbackEl.style.display = 'none';
      feedbackEl.textContent = '';
      return;
    }
    feedbackEl.textContent = message;
    feedbackEl.className = `explore-feedback-banner is-${variant}`;
    feedbackEl.style.display = 'block';
  }

  function renderCategoryPills() {
    if (!categoryPillsEl) return;
    categoryPillsEl.innerHTML = CATEGORIES.map((cat) => {
      const isActive = cat.key === selectedCategory;
      return `
        <button type="button" class="explore-cat-pill ${isActive ? 'active' : ''}" data-explore-cat="${cat.key}" aria-pressed="${isActive ? 'true' : 'false'}">
          ${escapeHtml(cat.label)}
        </button>
      `;
    }).join('');

    categoryPillsEl.querySelectorAll('.explore-cat-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectedCategory = btn.dataset.exploreCat || 'ALL';
        renderCategoryPills();
        loadPlaces();
      });
    });
  }

  function updateFooterSelection() {
    const selected = places.find((p) => p.place_id === selectedPlaceId) || places[0];
    if (!selected) {
      if (statusLabelEl) statusLabelEl.textContent = 'Chưa chọn địa điểm';
      if (statusTimeEl) statusTimeEl.textContent = '';
      if (btnApplyFooter) btnApplyFooter.disabled = true;
      return;
    }
    if (statusLabelEl) {
      statusLabelEl.textContent = `Đang chọn: ${selected.place_name}`;
    }
    if (statusTimeEl) {
      statusTimeEl.textContent = selected.opening_hours || '';
    }
    if (btnApplyFooter) {
      btnApplyFooter.disabled = false;
      const span = btnApplyFooter.querySelector('span');
      if (span) {
        span.textContent = isReplaceMode ? 'Chọn thay thế vào lịch trình' : 'Thêm vào lịch trình';
      }
    }
  }

  async function commitSelectedPlace(placeObj, triggerBtn = null) {
    if (isSubmitting || !placeObj) return;
    isSubmitting = true;
    showFeedback('');
    setButtonLoading(btnApplyFooter, true, isReplaceMode ? 'Đang thay thế...' : 'Đang thêm...');
    if (triggerBtn && triggerBtn !== btnApplyFooter) {
      setButtonLoading(triggerBtn, true, 'Đang lưu...');
    }

    try {
      await tripsService.applyPlaceToTripDay(tripId, targetDay, placeObj, replaceItemId);
      if (returnTo === 'edit_plan') {
        window.location.href = `edit_plan.html?trip_id=${encodeURIComponent(tripId)}&tab=manual&day=${targetDay}&added=1`;
      } else {
        window.location.href = `itinerary.html?trip_id=${encodeURIComponent(tripId)}&applied=1`;
      }
    } catch (err) {
      isSubmitting = false;
      setButtonLoading(btnApplyFooter, false);
      if (triggerBtn && triggerBtn !== btnApplyFooter) {
        setButtonLoading(triggerBtn, false);
      }
      const msg = err?.message || 'Không thể cập nhật địa điểm vào lịch trình lúc này.';
      showFeedback(msg, 'error');
      showToast(msg, 'error');
    }
  }

  function renderPlacesList() {
    if (!listWrapEl) return;

    if (places.length === 0) {
      renderEmptyState(listWrapEl, {
        title: 'Không tìm thấy địa điểm phù hợp',
        description: 'Hãy thử từ khóa khác hoặc chuyển về danh mục "Tất cả" để xem đầy đủ gợi ý bản địa.',
        icon: 'search',
        actionLabel: 'Xem tất cả địa điểm',
        onAction: () => {
          selectedCategory = 'ALL';
          searchQuery = '';
          if (searchInput) searchInput.value = '';
          renderCategoryPills();
          loadPlaces();
        },
        compact: true
      });
      updateFooterSelection();
      return;
    }

    clearLoadingState(listWrapEl);

    if (!places.some((p) => p.place_id === selectedPlaceId)) {
      selectedPlaceId = places[0].place_id;
    }

    listWrapEl.innerHTML = places
      .map((place) => {
        const isSel = place.place_id === selectedPlaceId;
        const catLabel = CATEGORY_LABELS[place.category] || 'Khám phá';
        const ctaText = isReplaceMode ? 'Chọn thay thế' : 'Thêm vào lịch trình';

        return `
          <article
            class="suggestion-option-card explore-place-card ${isSel ? 'selected' : ''}"
            data-place-id="${escapeHtml(place.place_id)}"
            role="radio"
            aria-checked="${isSel ? 'true' : 'false'}"
            tabindex="0"
          >
            <div class="suggestion-card-photo-box">
              <img
                src="${escapeHtml(place.image_url || FALLBACK_IMAGE)}"
                alt="${escapeHtml(place.place_name)}"
                class="suggestion-card-img"
                onerror="this.src='${FALLBACK_IMAGE}'"
              >
              <div class="suggestion-badge-pill ${place.is_indoor ? 'recommended' : 'culture'}">
                <span>${escapeHtml(catLabel)}${place.is_indoor ? ' · Trong nhà' : ''}</span>
              </div>
              <div class="suggestion-radio-circle" aria-hidden="true">
                <div class="suggestion-radio-dot"></div>
              </div>
            </div>

            <div class="suggestion-info-box">
              <div class="explore-card-title-row">
                <h2 class="suggestion-card-name">${escapeHtml(place.place_name)}</h2>
                <span class="explore-rating-pill">★ ${escapeHtml(place.rating || 4.6)}</span>
              </div>

              <div class="suggestion-card-meta-row">
                <span class="suggestion-meta-time">${escapeHtml(place.opening_hours || '08:00 - 17:00')}</span>
                <span class="suggestion-meta-shelter">• ${escapeHtml(formatVnd(place.estimated_cost))}</span>
              </div>

              ${place.cultural_note ? `<p class="explore-cultural-note">${escapeHtml(place.cultural_note)}</p>` : ''}

              <div class="explore-card-footer-row">
                <span class="explore-address-txt">${escapeHtml(place.address || '')}</span>
                <button type="button" class="btn-explore-quick-add" data-quick-place-id="${escapeHtml(place.place_id)}">
                  ${escapeHtml(ctaText)}
                </button>
              </div>
            </div>
          </article>
        `;
      })
      .join('');

    listWrapEl.querySelectorAll('.explore-place-card').forEach((card) => {
      card.addEventListener('click', (e) => {
        if (e.target.closest('.btn-explore-quick-add')) return;
        selectedPlaceId = card.dataset.placeId;
        renderPlacesList();
      });
    });

    listWrapEl.querySelectorAll('.btn-explore-quick-add').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const pid = btn.dataset.quickPlaceId;
        const chosen = places.find((p) => p.place_id === pid);
        if (chosen) commitSelectedPlace(chosen, btn);
      });
    });

    updateFooterSelection();
  }

  async function loadPlaces() {
    showFeedback('');
    if (listWrapEl) {
      renderLoadingState(listWrapEl, { message: 'Đang tải địa điểm khám phá...', variant: 'skeleton', count: 3 });
    }
    try {
      const res = await tripsService.fetchExplorePlaces({
        destination: active?.destination || 'Đà Lạt',
        category: selectedCategory,
        query: searchQuery
      });
      places = Array.isArray(res?.places) ? res.places : [];
      renderPlacesList();
    } catch (err) {
      places = [];
      const msg = err?.message || 'Không thể tải danh sách địa điểm khám phá. Vui lòng thử lại.';
      showFeedback('');
      renderErrorState(listWrapEl, {
        title: 'Không thể tải danh sách khám phá',
        message: msg,
        onRetry: loadPlaces
      });
      updateFooterSelection();
    }
  }

  searchInput?.addEventListener('input', () => {
    searchQuery = searchInput.value.trim();
    loadPlaces();
  });

  btnApplyFooter?.addEventListener('click', () => {
    const chosen = places.find((p) => p.place_id === selectedPlaceId) || places[0];
    if (chosen) commitSelectedPlace(chosen);
  });

  renderCategoryPills();
  loadPlaces();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSuggestionPage);
} else {
  initSuggestionPage();
}
