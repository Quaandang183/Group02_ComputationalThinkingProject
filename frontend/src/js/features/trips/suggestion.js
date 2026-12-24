/**
 * // Đường dẫn: frontend/src/js/features/trips/suggestion.js
 * TripWise - Cultural Explore & Alternative Suggestion Controller (src/screens/trip/suggestion.html)
 * Hỗ trợ:
 * - Chế độ Khám phá độc lập (không cần active_trip -> CTA "Tạo chuyến đi với điểm này" sang plan.html)
 * - Chế độ Thêm / Thay thế vào lịch trình (DRAFT hoặc ACTIVE) theo đúng trip_id & day_number
 * - Phân trang chuẩn API (limit, offset, total, has_more) + nút "Tải thêm"
 * - Khôi phục chọn ngày / khung giờ khác khi khung giờ tự động không khả thi
 */

import { escapeHtml, sanitizeImageUrl } from '../../core/auth-storage.js';
import { tripsService, formatTripCost, isTripStatusEditable } from '../../services/trips.service.js';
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
const EXPLORE_PAGE_LIMIT = 6;
const SEARCH_DEBOUNCE_MS = 380;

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

function initSuggestionPage() {
  initGlobalNetworkAndKeyboardGuard();
  const backBtn = document.getElementById('btnSuggestionBack');
  const titleEl = document.getElementById('suggestionPageTitle');
  const contextTitleEl = document.getElementById('suggestionContextTitle');
  const contextSubEl = document.getElementById('suggestionContextSub');
  const searchInput = document.getElementById('exploreSearchInput');
  const categoryPillsEl = document.getElementById('exploreCategoryPills');
  const resultsMetaEl = document.getElementById('exploreResultsMeta');
  const resultsCountEl = document.getElementById('exploreResultsCount');
  const listWrapEl = document.getElementById('explorePlacesList');
  const loadMoreWrapEl = document.getElementById('exploreLoadMoreWrap');
  const btnLoadMore = document.getElementById('btnExploreLoadMore');
  const feedbackEl = document.getElementById('exploreFeedbackBanner');
  const statusLabelEl = document.getElementById('statusLabel');
  const statusTimeEl = document.getElementById('statusTime');
  const btnApplyFooter = document.getElementById('btnApplyAlternative');
  const navItineraryLink = document.getElementById('suggestionNavItineraryLink');

  const params = new URLSearchParams(window.location.search);
  const explicitTripId = (params.get('trip_id') || '').trim();
  const modeParam = (params.get('mode') || '').trim();
  const replaceItemId = (params.get('replace_item_id') || '').trim();
  const isReplaceMode = Boolean(replaceItemId);
  const originParam = (params.get('origin') || '').trim();

  const storedMatching = [tripsService.getActiveTrip(), tripsService.getCurrentDraftTrip()].find(
    (t) => t && (!explicitTripId || t.trip_id === explicitTripId)
  );
  const isEditIntent = Boolean(explicitTripId || isReplaceMode || modeParam === 'add' || params.get('return_to') === 'edit_plan');
  const tripId = explicitTripId || (isEditIntent ? storedMatching?.trip_id || '' : '');
  let targetDay = Number(params.get('day') ?? 1);
  const hasActiveTrip = Boolean(tripId);
  const isStandaloneExplore = !hasActiveTrip && !isReplaceMode && modeParam !== 'add';

  const explicitReturnTo = (params.get('return_to') || '').trim();
  const REFERRER_STORAGE_KEY = 'tripwise_suggestion_referrer_v1';
  let sameOriginReferrer = '';
  try {
    if (document.referrer) {
      const refUrl = new URL(document.referrer, window.location.href);
      if (refUrl.origin === window.location.origin && !refUrl.pathname.endsWith('/suggestion.html')) {
        sameOriginReferrer = refUrl.href;
        sessionStorage.setItem(REFERRER_STORAGE_KEY, sameOriginReferrer);
      } else if (refUrl.origin === window.location.origin && refUrl.pathname.endsWith('/suggestion.html')) {
        const savedRef = sessionStorage.getItem(REFERRER_STORAGE_KEY) || '';
        if (savedRef && !savedRef.includes('suggestion.html')) {
          sameOriginReferrer = savedRef;
        }
      }
    } else {
      sessionStorage.removeItem(REFERRER_STORAGE_KEY);
    }
  } catch {
    sameOriginReferrer = '';
  }

  let inferredReturnTo = explicitReturnTo;
  if (!inferredReturnTo && sameOriginReferrer) {
    if (sameOriginReferrer.includes('/home.html')) inferredReturnTo = 'home';
    else if (sameOriginReferrer.includes('/edit_plan.html')) inferredReturnTo = 'edit_plan';
    else if (sameOriginReferrer.includes('/proposal.html')) inferredReturnTo = 'proposal';
    else if (sameOriginReferrer.includes('/map.html')) inferredReturnTo = 'map';
    else if (sameOriginReferrer.includes('/budget.html')) inferredReturnTo = 'budget';
    else if (sameOriginReferrer.includes('/profile.html')) inferredReturnTo = 'profile';
    else if (sameOriginReferrer.includes('/itinerary.html')) inferredReturnTo = 'itinerary';
  }
  const returnTo = inferredReturnTo || (replaceItemId ? 'edit_plan' : hasActiveTrip ? 'itinerary' : 'home');

  let loadedTrip = null;
  let tripLoadFailed = false;
  let targetDestination =
    params.get('destination') ||
    (storedMatching && (!explicitTripId || storedMatching.trip_id === explicitTripId) ? storedMatching.destination : '') ||
    (isStandaloneExplore ? 'Đà Lạt' : '');

  let selectedCategory = 'ALL';
  let searchQuery = params.get('query') || '';
  if (searchInput && searchQuery) {
    searchInput.value = searchQuery;
  }

  let places = [];
  let totalPlaces = 0;
  let currentOffset = 0;
  let hasMore = false;
  let selectedPlaceId = '';
  let isSubmitting = false;
  let isLoadingMore = false;
  let requestSeq = 0;
  let searchDebounceTimer = null;

  function buildBackUrl() {
    if (returnTo === 'edit_plan') {
      if (!tripId) return 'edit_plan.html';
      const qs = new URLSearchParams({
        trip_id: tripId,
        tab: 'manual',
        day: String(Number.isInteger(targetDay) && targetDay >= 1 ? targetDay : 1)
      });
      if (originParam) qs.set('return_to', originParam);
      return `edit_plan.html?${qs.toString()}`;
    }
    if (returnTo === 'proposal') {
      const qs = new URLSearchParams();
      if (tripId) qs.set('trip_id', tripId);
      if (Number.isInteger(targetDay) && targetDay >= 1) qs.set('day', String(targetDay));
      return `proposal.html${qs.toString() ? `?${qs.toString()}` : ''}`;
    }
    if (returnTo === 'home' || (isStandaloneExplore && !sameOriginReferrer)) {
      return 'home.html';
    }
    if (returnTo === 'map') {
      const qs = new URLSearchParams();
      if (tripId) qs.set('trip_id', tripId);
      if (Number.isInteger(targetDay) && targetDay >= 1) qs.set('day', String(targetDay));
      return `map.html${qs.toString() ? `?${qs.toString()}` : ''}`;
    }
    if (returnTo === 'budget') {
      return `../finance/budget.html${tripId ? `?trip_id=${encodeURIComponent(tripId)}` : ''}`;
    }
    if (returnTo === 'profile') {
      return '../account/profile.html';
    }
    const qs = new URLSearchParams();
    if (tripId) qs.set('trip_id', tripId);
    if (Number.isInteger(targetDay) && targetDay >= 1) qs.set('day', String(targetDay));
    return `itinerary.html${qs.toString() ? `?${qs.toString()}` : ''}`;
  }

  function refreshHeaderContext() {
    if (titleEl) {
      titleEl.textContent = isReplaceMode ? 'Chọn điểm thay thế' : 'Khám phá văn hóa';
    }
    if (contextTitleEl) {
      if (isReplaceMode) {
        contextTitleEl.textContent = `Thay thế điểm dừng trong Ngày ${targetDay}`;
      } else if (isStandaloneExplore) {
        contextTitleEl.textContent = 'Khám phá văn hóa & ẩm thực bản địa';
      } else {
        contextTitleEl.textContent = `Khám phá & Thêm điểm vào Ngày ${targetDay}`;
      }
    }
    if (contextSubEl) {
      const destLabel = targetDestination || 'điểm đến chuyến đi';
      contextSubEl.textContent = isStandaloneExplore
        ? `Xem gợi ý đặc sắc tại ${destLabel} và tạo chuyến đi bất cứ lúc nào`
        : `Điểm đến bản địa đặc sắc tại ${destLabel}`;
    }
    if (backBtn) {
      backBtn.href = buildBackUrl();
    }
    if (navItineraryLink) {
      const qs = new URLSearchParams();
      if (tripId) qs.set('trip_id', tripId);
      if (Number.isInteger(targetDay) && targetDay >= 1) qs.set('day', String(targetDay));
      navItineraryLink.href = `itinerary.html${qs.toString() ? `?${qs.toString()}` : ''}`;
      if (isStandaloneExplore) {
        navItineraryLink.classList.remove('active');
      }
    }
  }

  if (backBtn) {
    backBtn.addEventListener('click', (e) => {
      if (isStandaloneExplore && sameOriginReferrer && returnTo === 'home' && sameOriginReferrer.includes('/home.html') && window.history.length > 1) {
        e.preventDefault();
        window.history.back();
      }
    });
  }
  refreshHeaderContext();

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

  function showSlotRecoveryControls(errorMessage, failedPlace) {
    if (!feedbackEl || !loadedTrip) {
      showFeedback(errorMessage, 'error');
      return;
    }
    const validDays = (loadedTrip.days || []).filter(
      (d) =>
        String(d.day_type || '').toUpperCase() !== 'TRANSPORT_ONLY' &&
        !(Array.isArray(loadedTrip.transport_only_days) && loadedTrip.transport_only_days.includes(Number(d.day_number)))
    );
    feedbackEl.className = 'explore-feedback-banner is-error';
    feedbackEl.style.display = 'block';
    feedbackEl.innerHTML = `
      <div style="margin-bottom:8px;font-weight:600;">${escapeHtml(errorMessage)}</div>
      <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12.5px;">
        ${
          !isReplaceMode && validDays.length > 1
            ? `<label style="display:inline-flex;align-items:center;gap:4px;">
                <span>Đổi ngày:</span>
                <select id="recoveryDaySelect" style="padding:4px 8px;border-radius:8px;border:1px solid #d6c5b3;">
                  ${validDays
                    .map(
                      (d) =>
                        `<option value="${d.day_number}" ${Number(d.day_number) === Number(targetDay) ? 'selected' : ''}>Ngày ${d.day_number}${d.date ? ` (${escapeHtml(d.date)})` : ''}</option>`
                    )
                    .join('')}
                </select>
              </label>`
            : ''
        }
        <label style="display:inline-flex;align-items:center;gap:4px;">
          <span>Giờ:</span>
          <input type="time" id="recoveryStartTime" value="09:00" style="padding:3px 6px;border-radius:8px;border:1px solid #d6c5b3;">
          <span>–</span>
          <input type="time" id="recoveryEndTime" value="10:30" style="padding:3px 6px;border-radius:8px;border:1px solid #d6c5b3;">
        </label>
        <button type="button" id="btnRetryWithCustomSlot" style="padding:5px 12px;border-radius:999px;border:0;background:#162844;color:#fff;font-weight:600;cursor:pointer;">
          Lưu với khung giờ này
        </button>
      </div>
    `;
    const daySel = feedbackEl.querySelector('#recoveryDaySelect');
    daySel?.addEventListener('change', () => {
      const nextDay = Number(daySel.value);
      if (Number.isInteger(nextDay) && nextDay >= 1) {
        targetDay = nextDay;
        params.set('day', String(targetDay));
        try {
          window.history.replaceState(null, '', `?${params.toString()}`);
        } catch {}
        refreshHeaderContext();
      }
    });
    const retryBtn = feedbackEl.querySelector('#btnRetryWithCustomSlot');
    retryBtn?.addEventListener('click', () => {
      const chosenDay = daySel ? Number(daySel.value) : targetDay;
      if (Number.isInteger(chosenDay) && chosenDay >= 1) {
        targetDay = chosenDay;
        refreshHeaderContext();
      }
      const st = feedbackEl.querySelector('#recoveryStartTime')?.value || '';
      const et = feedbackEl.querySelector('#recoveryEndTime')?.value || '';
      if (failedPlace && st && et) {
        commitSelectedPlace(failedPlace, retryBtn, { start_time: st, end_time: et });
      }
    });
  }

  function getPrimaryCtaLabel(compact = false) {
    if (isReplaceMode) return compact ? 'Chọn thay thế' : 'Chọn thay thế vào lịch trình';
    if (isStandaloneExplore) return compact ? 'Tạo chuyến đi' : 'Tạo chuyến đi với điểm này';
    return 'Thêm vào lịch trình';
  }

  function updatePaginationUi() {
    if (resultsMetaEl && resultsCountEl) {
      if (totalPlaces > 0 || places.length > 0) {
        resultsMetaEl.style.display = 'flex';
        resultsCountEl.textContent = `Hiển thị ${places.length} / ${Math.max(totalPlaces, places.length)} địa điểm`;
      } else {
        resultsMetaEl.style.display = 'none';
      }
    }

    if (loadMoreWrapEl && btnLoadMore) {
      if (hasMore && places.length > 0) {
        loadMoreWrapEl.style.display = 'flex';
        const remaining = Math.max(0, totalPlaces - places.length);
        const span = btnLoadMore.querySelector('span');
        if (span && !isLoadingMore) {
          span.textContent = remaining > 0 ? `Tải thêm (${remaining} địa điểm)` : 'Tải thêm địa điểm';
        }
      } else {
        loadMoreWrapEl.style.display = 'none';
      }
    }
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
        loadPlaces({ reset: true });
      });
    });
  }

  function updateFooterSelection() {
    if (tripLoadFailed || (hasActiveTrip && loadedTrip && !isTripStatusEditable(loadedTrip))) {
      if (btnApplyFooter) btnApplyFooter.disabled = true;
      return;
    }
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
      const cta = getPrimaryCtaLabel(false);
      btnApplyFooter.setAttribute('aria-label', cta);
      const span = btnApplyFooter.querySelector('span');
      if (span) {
        span.textContent = cta;
      }
    }
  }

  async function commitSelectedPlace(placeObj, triggerBtn = null, customSlot = null) {
    if (isSubmitting || !placeObj) return;

    if (isStandaloneExplore) {
      const destCity = String(placeObj.city || targetDestination || 'Đà Lạt').split(',')[0].trim();
      const qs = new URLSearchParams({
        destination: destCity,
        place: placeObj.place_name || ''
      });
      window.location.href = `plan.html?${qs.toString()}`;
      return;
    }

    if (tripLoadFailed || !tripId) {
      const errMsg = 'Chưa tải được dữ liệu chuyến đi cần chỉnh sửa. Vui lòng thử tải lại trước khi lưu.';
      showFeedback(errMsg, 'error');
      showToast(errMsg, 'error');
      return;
    }

    isSubmitting = true;
    showFeedback('');
    setButtonLoading(btnApplyFooter, true, isReplaceMode ? 'Đang thay thế...' : 'Đang thêm...');
    if (triggerBtn && triggerBtn !== btnApplyFooter) {
      setButtonLoading(triggerBtn, true, 'Đang lưu...');
    }

    try {
      if (!Number.isInteger(targetDay) || targetDay < 1) {
        throw new Error('Hãy chọn lại ngày hợp lệ cần chỉnh sửa.');
      }
      showFeedback('Đang kiểm tra lịch và lưu địa điểm…', 'info');
      const result = await tripsService.applyPlaceToTripDay(
        tripId,
        targetDay,
        placeObj,
        replaceItemId,
        loadedTrip?.revision,
        customSlot ? { customSlot } : {}
      );
      if (!result?.saved) throw new Error('Chưa xác nhận được thay đổi từ máy chủ.');
      const saved = encodeURIComponent(result?.confirmed_item?.place_id || placeObj.place_id);
      const actionKind = isReplaceMode ? 'replace' : 'add';
      if (returnTo === 'edit_plan') {
        const qs = new URLSearchParams({
          trip_id: tripId,
          tab: 'manual',
          day: String(targetDay),
          saved_place: result?.confirmed_item?.place_id || placeObj.place_id,
          saved_action: actionKind
        });
        if (originParam) qs.set('return_to', originParam);
        window.location.href = `edit_plan.html?${qs.toString()}`;
      } else if (returnTo === 'proposal' || String(result?.updated_trip?.status || '').toUpperCase() === 'DRAFT') {
        window.location.href = `proposal.html?trip_id=${encodeURIComponent(tripId)}&day=${targetDay}&saved_place=${saved}&saved_action=${actionKind}`;
      } else {
        window.location.href = `itinerary.html?trip_id=${encodeURIComponent(tripId)}&day=${targetDay}&saved_place=${saved}&saved_action=${actionKind}`;
      }
    } catch (err) {
      isSubmitting = false;
      setButtonLoading(btnApplyFooter, false);
      if (triggerBtn && triggerBtn !== btnApplyFooter) {
        setButtonLoading(triggerBtn, false);
      }
      const msg = err?.issues?.[0] || err?.message || 'Không thể cập nhật địa điểm vào lịch trình lúc này.';
      const canRecoverSlot =
        loadedTrip &&
        !/chuyến đi|đã có|check-in|chi phí|thay đổi|CONCURRENT/i.test(`${err?.code || ''} ${msg}`);
      if (canRecoverSlot) {
        showSlotRecoveryControls(msg, placeObj);
      } else {
        showFeedback(msg, 'error');
      }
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
          loadPlaces({ reset: true });
        },
        compact: true
      });
      updatePaginationUi();
      updateFooterSelection();
      return;
    }

    clearLoadingState(listWrapEl);

    if (!places.some((p) => p.place_id === selectedPlaceId)) {
      selectedPlaceId = places[0].place_id;
    }

    const cardCtaText = getPrimaryCtaLabel(true);
    const disableQuickAdd = tripLoadFailed || (hasActiveTrip && loadedTrip && !isTripStatusEditable(loadedTrip));

    listWrapEl.innerHTML = places
      .map((place) => {
        const isSel = place.place_id === selectedPlaceId;
        const catLabel = CATEGORY_LABELS[place.category] || 'Khám phá';
        const imgSrc = sanitizeImageUrl(place.image_url, FALLBACK_IMAGE);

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
                src="${escapeHtml(imgSrc)}"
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
                <span class="suggestion-meta-time">${escapeHtml(place.opening_hours || 'Chưa rõ giờ mở cửa')}</span>
                <span class="suggestion-meta-shelter">• ${escapeHtml(formatTripCost(place.estimated_cost))}</span>
              </div>

              ${place.cultural_note ? `<p class="explore-cultural-note">${escapeHtml(place.cultural_note)}</p>` : ''}

              <div class="explore-card-footer-row">
                <span class="explore-address-txt">${escapeHtml(place.address || '')}</span>
                <button type="button" class="btn-explore-quick-add" data-quick-place-id="${escapeHtml(place.place_id)}" ${disableQuickAdd ? 'disabled' : ''}>
                  ${escapeHtml(cardCtaText)}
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

    updatePaginationUi();
    updateFooterSelection();
  }

  async function ensureTargetTripLoaded() {
    if (isStandaloneExplore) return true;
    if (!tripId) {
      tripLoadFailed = true;
      if (btnApplyFooter) btnApplyFooter.disabled = true;
      renderErrorState(listWrapEl, {
        title: 'Thiếu thông tin chuyến đi',
        message: 'Không xác định được mã chuyến đi cần chỉnh sửa. Vui lòng quay lại lịch trình và chọn lại.',
        onRetry: () => bootstrapSuggestionPage()
      });
      return false;
    }
    try {
      const { trip } = await tripsService.getTripDetail(tripId);
      if (!trip || trip.trip_id !== tripId) {
        throw new Error('Không tìm thấy dữ liệu chuyến đi cần chỉnh sửa.');
      }
      loadedTrip = trip;
      tripLoadFailed = false;
      if (!params.get('destination') && trip.destination) {
        targetDestination = trip.destination;
      }
      refreshHeaderContext();

      if (!isTripStatusEditable(trip)) {
        showFeedback('Chuyến đi này đã kết thúc, không thể thêm hoặc thay thế địa điểm.', 'error');
        if (btnApplyFooter) btnApplyFooter.disabled = true;
      } else {
        const dayObj = (trip.days || []).find((d) => Number(d.day_number) === Number(targetDay));
        if (!Number.isInteger(targetDay) || targetDay < 1 || !dayObj) {
          showFeedback(`Ngày ${params.get('day') || targetDay} không tồn tại trong chuyến đi này. Hãy quay lại và chọn ngày hợp lệ.`, 'error');
        } else if (
          String(dayObj.day_type || '').toUpperCase() === 'TRANSPORT_ONLY' ||
          (Array.isArray(trip.transport_only_days) && trip.transport_only_days.includes(Number(targetDay)))
        ) {
          showFeedback(`Ngày ${targetDay} chỉ dành cho di chuyển cố định. Vui lòng chọn ngày tham quan khác.`, 'error');
        }
      }
      return true;
    } catch (err) {
      loadedTrip = null;
      tripLoadFailed = true;
      places = [];
      updateFooterSelection();
      const msg = err?.message || 'Không thể tải dữ liệu chuyến đi cần chỉnh sửa. Vui lòng thử lại.';
      showFeedback(msg, 'error');
      renderErrorState(listWrapEl, {
        title: 'Không thể tải chuyến đi',
        message: msg,
        onRetry: () => bootstrapSuggestionPage()
      });
      return false;
    }
  }

  async function loadPlaces({ reset = true } = {}) {
    if (tripLoadFailed) return;
    const seq = ++requestSeq;

    if (reset) {
      currentOffset = 0;
      hasMore = false;
      if (loadMoreWrapEl) loadMoreWrapEl.style.display = 'none';
      if (listWrapEl) {
        renderLoadingState(listWrapEl, { message: 'Đang tải địa điểm khám phá...', variant: 'skeleton', count: 3 });
      }
    } else {
      if (isLoadingMore || !hasMore) return;
      isLoadingMore = true;
      setButtonLoading(btnLoadMore, true, 'Đang tải thêm...');
    }

    try {
      const res = await tripsService.fetchExplorePlaces({
        destination: targetDestination,
        category: selectedCategory,
        query: searchQuery,
        limit: EXPLORE_PAGE_LIMIT,
        offset: reset ? 0 : currentOffset
      });

      if (seq !== requestSeq) return;

      const batch = Array.isArray(res?.places) ? res.places : [];
      if (reset) {
        places = batch;
      } else {
        const existingIds = new Set(places.map((p) => p.place_id));
        batch.forEach((item) => {
          if (!existingIds.has(item.place_id)) {
            places.push(item);
            existingIds.add(item.place_id);
          }
        });
      }

      totalPlaces = Number.isFinite(Number(res?.total)) ? Number(res.total) : places.length;
      currentOffset = places.length;
      hasMore = typeof res?.has_more === 'boolean' ? res.has_more : currentOffset < totalPlaces;

      renderPlacesList();
    } catch (err) {
      if (seq !== requestSeq) return;
      const msg = err?.message || 'Không thể tải danh sách địa điểm khám phá. Vui lòng thử lại.';
      if (reset) {
        places = [];
        totalPlaces = 0;
        hasMore = false;
        renderErrorState(listWrapEl, {
          title: 'Không thể tải danh sách khám phá',
          message: msg,
          onRetry: () => loadPlaces({ reset: true })
        });
        updatePaginationUi();
        updateFooterSelection();
      } else {
        showFeedback(msg, 'error');
        showToast(msg, 'error');
      }
    } finally {
      if (!reset && seq === requestSeq) {
        isLoadingMore = false;
        setButtonLoading(btnLoadMore, false);
        updatePaginationUi();
      }
    }
  }

  searchInput?.addEventListener('input', () => {
    const nextVal = searchInput.value.trim();
    if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
    searchDebounceTimer = setTimeout(() => {
      searchDebounceTimer = null;
      if (nextVal !== searchQuery) {
        searchQuery = nextVal;
        loadPlaces({ reset: true });
      }
    }, SEARCH_DEBOUNCE_MS);
  });

  searchInput?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (searchDebounceTimer) {
        clearTimeout(searchDebounceTimer);
        searchDebounceTimer = null;
      }
      searchQuery = searchInput.value.trim();
      loadPlaces({ reset: true });
    }
  });

  btnLoadMore?.addEventListener('click', () => {
    loadPlaces({ reset: false });
  });

  btnApplyFooter?.addEventListener('click', () => {
    const chosen = places.find((p) => p.place_id === selectedPlaceId) || places[0];
    if (chosen) commitSelectedPlace(chosen);
  });

  async function bootstrapSuggestionPage() {
    renderCategoryPills();
    if (listWrapEl) {
      renderLoadingState(listWrapEl, { message: 'Đang chuẩn bị dữ liệu chuyến đi...', variant: 'skeleton', count: 3 });
    }
    const ok = await ensureTargetTripLoaded();
    if (!ok) return;
    await loadPlaces({ reset: true });
  }

  bootstrapSuggestionPage();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSuggestionPage);
} else {
  initSuggestionPage();
}
