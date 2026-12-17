/**
 * // Đường dẫn: frontend/src/js/features/account/profile.js
 * TripWise - Account Profile, Preferences, Synced Trip History & Logout Controller
 * Chuẩn hóa Real API Mode: Auth Guard, Loading/Empty/Error+Retry, không fallback MOCK_*, không báo thành công giả.
 */

import { isMockApiEnabled } from '../../core/config.js';
import {
  getCurrentUser,
  requireAuth,
  escapeHtml,
  sanitizeImageUrl
} from '../../core/auth-storage.js';
import { authService } from '../../services/auth.service.js';
import { tripsService, TRIP_STORAGE_KEYS } from '../../services/trips.service.js';
import {
  lovedPlacesService,
  LOVED_PLACES_STORAGE_KEY,
  normalizeVietnameseText
} from '../../services/loved-places.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE, MOCK_USER } from '../../services/mock-data.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast,
  setButtonLoading,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const DEFAULT_AVATAR_URL = '../../images/avatars/avatar.png';

function parseIso(isoStr) {
  const m = String(isoStr || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return null;
  return { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) };
}

function formatDateVN(isoStr) {
  const p = parseIso(isoStr);
  if (!p) return isoStr || '';
  return `${String(p.d).padStart(2, '0')}/${String(p.m).padStart(2, '0')}/${p.y}`;
}

function countUserCheckins() {
  try {
    const raw = localStorage.getItem(TRIP_STORAGE_KEYS.CHECKINS);
    if (!raw) return 0;
    const store = JSON.parse(raw);
    if (!store || typeof store !== 'object') return 0;
    let total = 0;
    Object.values(store).forEach((rec) => {
      if (rec?.user_checked_in) total += 1;
    });
    return total;
  } catch {
    return 0;
  }
}

function getStatusBadgeMeta(status) {
  const s = String(status || 'ACTIVE').toUpperCase();
  if (s === 'DRAFT') return { label: 'DRAFT', cls: 'is-draft' };
  if (s === 'COMPLETED') return { label: 'HOÀN THÀNH', cls: 'is-completed' };
  return { label: 'ACTIVE', cls: 'is-active' };
}

function normalizeHistoryItem(item) {
  if (!item || typeof item !== 'object') return null;
  const start = parseIso(item.start_date) || { y: 2026, m: 10, d: 24 };
  const dateRange =
    item.start_date && item.end_date
      ? `${formatDateVN(item.start_date)} – ${formatDateVN(item.end_date)}`
      : item.date || '';

  const stopsCount =
    Number(item.places_count) > 0
      ? Number(item.places_count)
      : Array.isArray(item.days)
        ? item.days.reduce((sum, day) => sum + (day.items?.length || 0), 0)
        : Math.max(0, Number(item.days_count) || 0);

  return {
    trip_id: item.trip_id || item.id || '',
    status: String(item.status || 'ACTIVE').toUpperCase(),
    title: item.title || 'Chuyến đi TripWise',
    location: item.destination || 'Việt Nam',
    date: dateRange,
    month: start.m,
    year: start.y,
    places: stopsCount > 0 ? `${stopsCount} địa điểm` : `${Math.max(1, Number(item.days_count) || 1)} ngày`,
    timestamp: start.y * 10000 + start.m * 100 + start.d,
    raw: item
  };
}

function buildSyncedHistoryList(remoteTrips = null) {
  const seen = new Set();
  const combined = [];

  const pushUnique = (rawItem) => {
    const norm = normalizeHistoryItem(rawItem);
    if (!norm) return;
    const key = norm.trip_id || norm.title;
    if (!key || seen.has(key)) return;
    seen.add(key);
    combined.push(norm);
  };

  if (!isMockApiEnabled()) {
    const source = Array.isArray(remoteTrips) ? remoteTrips : tripsService.getTripsHistory();
    source.forEach(pushUnique);
    return combined;
  }

  const draft = tripsService.getCurrentDraftTrip();
  const active = tripsService.getActiveTrip();
  const rawHistory = tripsService.getTripsHistory();
  const isExplicitlyEmpty = (() => {
    try {
      return typeof localStorage !== 'undefined' && localStorage.getItem('tripwise_trips_empty') === 'true';
    } catch {
      return false;
    }
  })();

  if (draft && draft.status === 'DRAFT') {
    pushUnique(draft);
  }
  if (active) {
    pushUnique(active);
  } else if (isMockApiEnabled() && !isExplicitlyEmpty && rawHistory.length > 0) {
    pushUnique(MOCK_APPLIED_TRIP_ACTIVE);
  }
  for (const h of rawHistory) {
    pushUnique(h);
  }

  return combined;
}

function ensureModalErrorBox(modalEl, boxId) {
  if (!modalEl) return null;
  let box = document.getElementById(boxId);
  if (box) return box;

  box = document.createElement('div');
  box.id = boxId;
  box.setAttribute('role', 'alert');
  Object.assign(box.style, {
    display: 'none',
    padding: '10px 12px',
    borderRadius: '10px',
    fontSize: '12.5px',
    lineHeight: '1.4',
    fontWeight: '500',
    marginBottom: '10px',
    backgroundColor: '#FEF2F2',
    border: '1px solid #FECACA',
    color: '#B91C1C'
  });

  const header = modalEl.querySelector('.change-profile-header, .modal-header-row');
  if (header && header.parentNode) {
    header.parentNode.insertBefore(box, header.nextSibling);
  }
  return box;
}

function setBoxError(box, msg) {
  if (!box) return;
  if (!msg) {
    box.style.display = 'none';
    box.textContent = '';
    return;
  }
  box.textContent = msg;
  box.style.display = 'block';
}

function initProfilePage() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;

  // Identity DOM
  const scrollContent = document.querySelector('.profile-redesign-container') || document.querySelector('.subpage-scroll-content');
  const heroSection = document.querySelector('.profile-hero-section');
  const tabsSection = document.querySelector('.profile-tabs-section');
  const bottomActionsRow = document.querySelector('.profile-actions-bottom-row');
  const avatarImg = document.querySelector('.profile-avatar-img');
  const initialDefaultAvatar = avatarImg?.getAttribute('src') || DEFAULT_AVATAR_URL;
  const fullNameEl = document.querySelector('.profile-full-name');
  const emailSubEl = document.getElementById('profileEmailText');
  const bioEl = document.querySelector('.profile-bio-text');
  const statTripsEl = document.getElementById('statTripsCount');
  const statLovedEl = document.getElementById('statLovedCount');
  const statCheckinsEl = document.getElementById('statCheckinsCount');

  // State slot (Loading / Error + Retry)
  let profileStateSlot = document.getElementById('profileApiStateSlot');
  if (!profileStateSlot && scrollContent) {
    profileStateSlot = document.createElement('div');
    profileStateSlot.id = 'profileApiStateSlot';
    profileStateSlot.style.display = 'none';
    scrollContent.insertBefore(profileStateSlot, scrollContent.firstChild);
  }

  // Modals & Controls (Gu du lịch đã được gộp trực tiếp vào modalChangeProfile)
  const modalChangeProfile = document.getElementById('modalChangeProfile');
  const editProfileForm = document.getElementById('formEditProfile');
  const previewAvatarImg = document.getElementById('previewProfileAvatarImg');
  const inputAvatarFile = document.getElementById('inputProfileAvatarFile');
  const btnChangeAvatar = document.getElementById('btnChangeProfileAvatar');
  const inputEmail = document.getElementById('inputProfileEmail');
  const inputFullName = document.getElementById('inputProfileFullName');
  const inputBio = document.getElementById('inputProfileBio');
  const prefTagBtns = Array.from(document.querySelectorAll('#modalChangeProfile .plan-tag-btn'));
  const btnSubmitProfile = document.getElementById('btnSubmitEditProfile');
  const editProfileErrorBox = ensureModalErrorBox(modalChangeProfile, 'editProfileErrorBox');

  const langModal = document.getElementById('modalLanguage');
  const selectLang = document.getElementById('selectProfileLanguage');
  const selectCurrency = document.getElementById('selectProfileCurrency');
  const btnSaveLang = document.getElementById('btnSaveLanguage');
  const langErrorBox = ensureModalErrorBox(langModal, 'langErrorBox');

  const tabLovedBtn = document.getElementById('tabProfileLoved');
  const tabHistoryBtn = document.getElementById('tabProfileHistory');
  const panelLoved = document.getElementById('panelProfileLoved');
  const panelHistory = document.getElementById('panelProfileHistory');
  const lovedSearchInput = document.getElementById('profileLovedSearchInput');
  const lovedFiltersRow = document.getElementById('profileLovedFiltersRow');
  const lovedCardsGrid = document.getElementById('profileLovedCardsGrid');

  const historySearchInput = document.getElementById('profileHistorySearchInput');
  const historyList = document.getElementById('historyTripsList');
  const filterMonth = document.getElementById('historyFilterMonth');
  const filterYear = document.getElementById('historyFilterYear');
  const btnSortNewest = document.getElementById('btnSortNewest');
  const btnSortOldest = document.getElementById('btnSortOldest');

  const btnConfirmLogout = document.getElementById('btnConfirmLogoutAction');

  let currentUser = getCurrentUser() || (isMockApiEnabled() ? MOCK_USER : null);
  let loadedTrips = null;
  let currentSortOrder = 'newest';
  let currentLovedCategory = 'all';
  let activeProfileTab = 'loved';
  let pendingAvatarUrl = initialDefaultAvatar;

  function resizeAvatarFileToDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error('Không thể đọc tệp ảnh đã chọn.'));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error('Tệp đã chọn không phải ảnh hợp lệ.'));
        img.onload = () => {
          const size = 256;
          const canvas = document.createElement('canvas');
          canvas.width = size;
          canvas.height = size;
          const ctx = canvas.getContext('2d');
          if (!ctx) {
            resolve(String(reader.result || ''));
            return;
          }
          const minSide = Math.min(img.width, img.height);
          const sx = Math.max(0, (img.width - minSide) / 2);
          const sy = Math.max(0, (img.height - minSide) / 2);
          ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);
          resolve(canvas.toDataURL('image/jpeg', 0.85));
        };
        img.src = String(reader.result || '');
      };
      reader.readAsDataURL(file);
    });
  }

  function openModal(id) {
    setBoxError(editProfileErrorBox, '');
    setBoxError(langErrorBox, '');
    document.getElementById(id)?.classList.add('active');
  }
  function closeModal(id) {
    document.getElementById(id)?.classList.remove('active');
  }

  function setProfileMainVisible(visible) {
    const val = visible ? '' : 'none';
    if (heroSection) heroSection.style.display = val;
    if (tabsSection) tabsSection.style.display = val;
    if (bottomActionsRow) bottomActionsRow.style.display = val;
  }

  function setActiveProfileTab(tabName) {
    const isHistory = tabName === 'history';
    activeProfileTab = isHistory ? 'history' : 'loved';

    tabLovedBtn?.classList.toggle('active', !isHistory);
    tabLovedBtn?.setAttribute('aria-selected', !isHistory ? 'true' : 'false');
    tabHistoryBtn?.classList.toggle('active', isHistory);
    tabHistoryBtn?.setAttribute('aria-selected', isHistory ? 'true' : 'false');

    if (panelLoved) {
      panelLoved.classList.toggle('active', !isHistory);
      panelLoved.hidden = isHistory;
    }
    if (panelHistory) {
      panelHistory.classList.toggle('active', isHistory);
      panelHistory.hidden = !isHistory;
    }

    if (isHistory) {
      renderHistory();
    } else {
      renderProfileLovedPlaces();
    }
  }

  // ---------------------------------------------------------------------------
  // 1. Hydrate User Profile, Preferences & Live Stats
  // ---------------------------------------------------------------------------
  function applyUserToProfileDom(user, tripsList = null) {
    if (!user || typeof user !== 'object') return;
    currentUser = user;

    const displayName = user.full_name || user.name || (isMockApiEnabled() ? 'Linh Nguyễn' : 'Người dùng TripWise');
    const email = user.email || '';
    const avatarUrl = sanitizeImageUrl(user.avatar_url, initialDefaultAvatar);
    const bio = typeof user.bio === 'string' && user.bio.trim() ? user.bio.trim() : 'Chưa có mô tả cá nhân';
    const styles = Array.isArray(user.preferences?.travel_styles) ? user.preferences.travel_styles : [];

    pendingAvatarUrl = avatarUrl;

    if (fullNameEl) fullNameEl.textContent = displayName;
    if (emailSubEl) emailSubEl.textContent = email;
    if (bioEl) bioEl.textContent = bio;
    if (avatarImg) {
      avatarImg.src = avatarUrl;
      avatarImg.alt = displayName;
    }
    if (previewAvatarImg) {
      previewAvatarImg.src = avatarUrl;
    }
    if (inputAvatarFile) {
      inputAvatarFile.value = '';
    }

    if (inputEmail) inputEmail.value = email;
    if (inputFullName) inputFullName.value = displayName;
    if (inputBio) inputBio.value = typeof user.bio === 'string' ? user.bio : '';

    const normalizedStyles = new Set(styles.map((s) => String(s).trim().toLowerCase()));
    prefTagBtns.forEach((btn) => {
      const tagValue = btn.dataset.prefTag || btn.textContent.replace(/^✓\s*/, '').trim();
      const isSelected = normalizedStyles.has(tagValue.toLowerCase());
      btn.classList.toggle('selected', isSelected);
      btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
      btn.textContent = isSelected ? `✓ ${tagValue}` : tagValue;
    });

    if (selectLang && user.preferences?.language) {
      selectLang.value = user.preferences.language;
    }
    if (selectCurrency && user.preferences?.currency) {
      selectCurrency.value = user.preferences.currency;
    }

    const trips = buildSyncedHistoryList(tripsList);
    if (statTripsEl) statTripsEl.textContent = String(trips.length);

    const lovedPlaces = lovedPlacesService.getAll();
    const lovedCount = lovedPlaces.length || (!isMockApiEnabled() ? Number(user.stats?.saved_places || 0) : 0);
    if (statLovedEl) {
      statLovedEl.textContent = String(lovedCount);
    }

    const liveCheckins = countUserCheckins();
    const displayCheckins = liveCheckins > 0 ? liveCheckins : Number(user.stats?.checkins || user.stats?.checked_in_places || 0);
    if (statCheckinsEl) {
      statCheckinsEl.textContent = String(displayCheckins);
    }
  }

  // ---------------------------------------------------------------------------
  // 2A. Render Synchronized Loved Places Inline Tab
  // ---------------------------------------------------------------------------
  function renderProfileLovedPlaces() {
    if (!lovedCardsGrid) return;
    const allPlaces = lovedPlacesService.getAll();
    if (statLovedEl) {
      statLovedEl.textContent = String(allPlaces.length);
    }

    const query = lovedSearchInput?.value || '';
    const filtered = lovedPlacesService.filterAndSearch(allPlaces, {
      category: currentLovedCategory,
      query
    });

    if (allPlaces.length === 0) {
      lovedCardsGrid.innerHTML = '';
      renderEmptyState(lovedCardsGrid, {
        title: 'Chưa có địa điểm yêu thích',
        description: 'Hãy khám phá thêm các điểm đến văn hóa & ẩm thực để lưu lại cho chuyến đi của bạn.',
        icon: 'compass',
        compact: true
      });
      return;
    }

    if (filtered.length === 0) {
      lovedCardsGrid.innerHTML = '';
      renderEmptyState(lovedCardsGrid, {
        title: 'Không tìm thấy địa điểm',
        description: 'Thử từ khóa khác hoặc bỏ bộ lọc danh mục đang chọn.',
        icon: 'search',
        actionLabel: 'Xem tất cả',
        onAction: () => {
          currentLovedCategory = 'all';
          if (lovedSearchInput) lovedSearchInput.value = '';
          lovedFiltersRow?.querySelectorAll('.btn-loved-filter').forEach((b) => {
            b.classList.toggle('active', b.getAttribute('data-filter') === 'all');
          });
          renderProfileLovedPlaces();
        },
        compact: true
      });
      return;
    }

    lovedCardsGrid.innerHTML = lovedPlacesService.buildCardsHtml(filtered);
  }

  // ---------------------------------------------------------------------------
  // 2B. Render Synced Trip History (ACTIVE -> itinerary.html, DRAFT -> proposal.html)
  // ---------------------------------------------------------------------------
  function renderHistory() {
    if (!historyList) return;
    const trips = buildSyncedHistoryList(loadedTrips);
    const selMonth = filterMonth ? filterMonth.value : 'all';
    const selYear = filterYear ? filterYear.value : 'all';
    const searchQuery = normalizeVietnameseText(historySearchInput?.value || '');

    if (trips.length === 0) {
      historyList.innerHTML = '';
      renderEmptyState(historyList, {
        title: 'Chưa có chuyến đi nào',
        description: 'Tài khoản của bạn hiện chưa có chuyến đi nào được lưu. Hãy lập kế hoạch đầu tiên cùng TripWise!',
        icon: 'compass',
        actionLabel: 'Tạo chuyến đi mới',
        onAction: () => {
          window.location.href = '../trip/plan.html';
        },
        compact: true
      });
      return;
    }

    const filtered = trips
      .filter((trip) => {
        if (selMonth !== 'all' && trip.month !== parseInt(selMonth, 10)) return false;
        if (selYear !== 'all' && trip.year !== parseInt(selYear, 10)) return false;
        if (searchQuery) {
          const hay = normalizeVietnameseText(`${trip.title} ${trip.location} ${trip.date}`);
          if (!hay.includes(searchQuery)) return false;
        }
        return true;
      })
      .sort((a, b) => (currentSortOrder === 'newest' ? b.timestamp - a.timestamp : a.timestamp - b.timestamp));

    historyList.innerHTML = '';

    if (filtered.length === 0) {
      renderEmptyState(historyList, {
        title: 'Không có chuyến đi nào',
        description: 'Không tìm thấy chuyến đi phù hợp với từ khóa hoặc bộ lọc đang chọn.',
        icon: 'compass',
        actionLabel: 'Xem tất cả chuyến đi',
        onAction: () => {
          if (filterMonth) filterMonth.value = 'all';
          if (filterYear) filterYear.value = 'all';
          if (historySearchInput) historySearchInput.value = '';
          renderHistory();
        },
        compact: true
      });
      return;
    }

    filtered.forEach((trip) => {
      const badge = getStatusBadgeMeta(trip.status);
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'history-trip-card';
      card.dataset.tripId = trip.trip_id;
      card.dataset.tripStatus = trip.status;
      card.innerHTML = `
        <div class="history-trip-main">
          <div class="history-trip-title-row">
            <span class="history-trip-title">${escapeHtml(trip.title)}</span>
            <span class="history-status-badge ${badge.cls}">${escapeHtml(badge.label)}</span>
          </div>
          <div class="history-trip-location">${escapeHtml(trip.location)}</div>
          <div class="history-trip-date-row">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#1F3D2E" stroke-width="2"><rect width="18" height="18" x="3" y="4" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
            <span>${escapeHtml(trip.date)}</span>
          </div>
        </div>
        <div class="history-trip-right">
          <span class="history-trip-count-badge">${escapeHtml(trip.places)}</span>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#75816F" stroke-width="2"><path d="m9 18 6-6-6-6"/></svg>
        </div>
      `;

      card.addEventListener('click', async () => {
        const qs = trip.trip_id ? `?trip_id=${encodeURIComponent(trip.trip_id)}` : '';
        if (trip.status === 'DRAFT') {
          if (trip.raw && trip.raw.days) {
            tripsService.saveDraftTrip(trip.raw);
          }
          window.location.href = `../trip/proposal.html${qs}`;
          return;
        }
        try {
          if (trip.trip_id) {
            await tripsService.getActiveTripOrById(trip.trip_id);
          }
        } catch {
          // Proceed directly with trip_id query string
        }
        window.location.href = `../trip/itinerary.html${qs}`;
      });

      historyList.appendChild(card);
    });
  }

  // ---------------------------------------------------------------------------
  // 3. Bind Modals, Edit Profile, Preferences, Language & Logout
  // ---------------------------------------------------------------------------
  document.getElementById('btnOpenChangeProfile')?.addEventListener('click', () => {
    if (currentUser) applyUserToProfileDom(currentUser, loadedTrips);
    openModal('modalChangeProfile');
  });
  tabLovedBtn?.addEventListener('click', () => setActiveProfileTab('loved'));
  tabHistoryBtn?.addEventListener('click', () => setActiveProfileTab('history'));

  document.getElementById('btnStatTrips')?.addEventListener('click', () => {
    setActiveProfileTab('history');
    tabsSection?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  document.getElementById('btnStatLoved')?.addEventListener('click', () => {
    setActiveProfileTab('loved');
    tabsSection?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  document.getElementById('btnOpenLanguage')?.addEventListener('click', () => openModal('modalLanguage'));
  document.getElementById('btnOpenLogout')?.addEventListener('click', () => openModal('modalLogoutSheet'));

  document.querySelectorAll('[data-close]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const modalId = btn.getAttribute('data-close');
      if (modalId) closeModal(modalId);
    });
  });

  document.querySelectorAll('.modal-backdrop-layer').forEach((layer) => {
    layer.addEventListener('click', (e) => {
      if (e.target === layer) layer.classList.remove('active');
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      document.querySelectorAll('.modal-backdrop-layer.active').forEach((m) => m.classList.remove('active'));
    }
  });

  if (window.location.hash === '#history') {
    setActiveProfileTab('history');
  } else if (window.location.hash === '#loved-places') {
    setActiveProfileTab('loved');
  }

  lovedFiltersRow?.querySelectorAll('.btn-loved-filter').forEach((btn) => {
    btn.addEventListener('click', () => {
      lovedFiltersRow.querySelectorAll('.btn-loved-filter').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      currentLovedCategory = btn.getAttribute('data-filter') || 'all';
      renderProfileLovedPlaces();
    });
  });

  lovedSearchInput?.addEventListener('input', () => {
    renderProfileLovedPlaces();
  });

  lovedCardsGrid?.addEventListener('click', (e) => {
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
      renderProfileLovedPlaces();
      showToast(`Đã bỏ "${placeName}" khỏi danh sách yêu thích.`, 'info', 2200);
    }, 180);
  });

  window.addEventListener('tripwise:loved-updated', renderProfileLovedPlaces);
  window.addEventListener('storage', (e) => {
    if (e.key === LOVED_PLACES_STORAGE_KEY) {
      renderProfileLovedPlaces();
    }
  });

  // Avatar Upload inside Edit Profile Modal (chọn ảnh trực tiếp, không mở thêm popup)
  btnChangeAvatar?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      inputAvatarFile?.click();
    }
  });

  inputAvatarFile?.addEventListener('change', async () => {
    setBoxError(editProfileErrorBox, '');
    const file = inputAvatarFile.files?.[0];
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      setBoxError(editProfileErrorBox, 'Vui lòng chọn tệp hình ảnh (PNG, JPG, WebP, GIF).');
      inputAvatarFile.value = '';
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      setBoxError(editProfileErrorBox, 'Dung lượng ảnh tối đa 8MB. Vui lòng chọn ảnh nhỏ hơn.');
      inputAvatarFile.value = '';
      return;
    }
    try {
      const dataUrl = await resizeAvatarFileToDataUrl(file);
      const safe = sanitizeImageUrl(dataUrl, initialDefaultAvatar);
      pendingAvatarUrl = safe;
      if (previewAvatarImg) previewAvatarImg.src = safe;
    } catch (err) {
      setBoxError(editProfileErrorBox, err?.message || 'Không thể xử lý ảnh đã chọn.');
    }
  });

  // Travel Preferences Tag Toggle inside Edit Profile Modal
  prefTagBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const rawText = btn.dataset.prefTag || btn.textContent.replace(/^✓\s*/, '').trim();
      const isSelected = btn.classList.toggle('selected');
      btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
      btn.textContent = isSelected ? `✓ ${rawText}` : rawText;
    });
  });

  // Edit Profile + Gu du lịch Submit (PUT /api/v1/auth/me) — KHÔNG báo thành công giả khi API lỗi
  editProfileForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    setBoxError(editProfileErrorBox, '');

    const fullName = inputFullName?.value?.trim() || '';
    const email = (currentUser?.email || inputEmail?.value || '').trim();
    const bio = inputBio?.value?.trim() || '';
    const nextAvatarUrl = sanitizeImageUrl(pendingAvatarUrl, initialDefaultAvatar);

    const selectedTags = prefTagBtns
      .filter((b) => b.classList.contains('selected'))
      .map((b) => b.dataset.prefTag || b.textContent.replace(/^✓\s*/, '').trim())
      .filter(Boolean);

    if (!fullName) {
      setBoxError(editProfileErrorBox, 'Vui lòng nhập họ và tên của bạn.');
      inputFullName?.focus();
      return;
    }
    if (!email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setBoxError(editProfileErrorBox, 'Vui lòng nhập địa chỉ email hợp lệ.');
      inputEmail?.focus();
      return;
    }

    setButtonLoading(btnSubmitProfile, true, 'Đang lưu...');
    try {
      const updated = await authService.updateProfile({
        full_name: fullName,
        email,
        bio,
        avatar_url: nextAvatarUrl,
        preferences: {
          ...(currentUser?.preferences || {}),
          travel_styles: selectedTags
        }
      });
      applyUserToProfileDom(updated, loadedTrips);
      closeModal('modalChangeProfile');
      showToast('Đã cập nhật hồ sơ & gu du lịch thành công!', 'success');
    } catch (err) {
      const msg = err?.message || 'Không thể cập nhật hồ sơ lúc này. Vui lòng thử lại.';
      setBoxError(editProfileErrorBox, msg);
      showToast(msg, 'error');
    } finally {
      setButtonLoading(btnSubmitProfile, false);
    }
  });

  // Language & Currency Save
  btnSaveLang?.addEventListener('click', async () => {
    setBoxError(langErrorBox, '');
    const language = selectLang?.value || 'vi-VN';
    const currency = selectCurrency?.value || 'VND';
    setButtonLoading(btnSaveLang, true, 'Đang áp dụng...');
    try {
      const updated = await authService.updateProfile({
        preferences: {
          ...(currentUser?.preferences || {}),
          language,
          currency
        }
      });
      applyUserToProfileDom(updated, loadedTrips);
      closeModal('modalLanguage');
      showToast('Đã lưu cài đặt ngôn ngữ & tiền tệ.', 'success');
    } catch (err) {
      const msg = err?.message || 'Không thể lưu cài đặt lúc này.';
      setBoxError(langErrorBox, msg);
      showToast(msg, 'error');
    } finally {
      setButtonLoading(btnSaveLang, false);
    }
  });

  // History Search, Filters & Sort
  historySearchInput?.addEventListener('input', renderHistory);
  filterMonth?.addEventListener('change', renderHistory);
  filterYear?.addEventListener('change', renderHistory);
  btnSortNewest?.addEventListener('click', () => {
    currentSortOrder = 'newest';
    btnSortNewest.classList.add('active');
    btnSortOldest?.classList.remove('active');
    renderHistory();
  });
  btnSortOldest?.addEventListener('click', () => {
    currentSortOrder = 'oldest';
    btnSortOldest.classList.add('active');
    btnSortNewest?.classList.remove('active');
    renderHistory();
  });

  // Logout Confirmation (xóa sạch cache tài khoản cũ, giữ nguyên cấu hình kết nối)
  btnConfirmLogout?.addEventListener('click', async () => {
    setButtonLoading(btnConfirmLogout, true, 'Đang đăng xuất...');
    await authService.logout();
    window.location.replace('../auth/login.html');
  });

  // ---------------------------------------------------------------------------
  // 4. Bootstrap Profile Data (Loading / Empty / Error + Retry)
  // ---------------------------------------------------------------------------
  async function loadProfileData() {
    if (isMockApiEnabled()) {
      if (profileStateSlot) profileStateSlot.style.display = 'none';
      setProfileMainVisible(true);
      if (currentUser) applyUserToProfileDom(currentUser);
      renderProfileLovedPlaces();
      renderHistory();
      return;
    }

    // Real API Mode: hiển thị Loading trong khi gọi GET /api/v1/auth/me + GET /api/v1/trips
    setProfileMainVisible(false);
    if (profileStateSlot) {
      profileStateSlot.style.display = 'block';
      renderLoadingState(profileStateSlot, {
        message: 'Đang tải hồ sơ và lịch sử chuyến đi...',
        variant: 'skeleton',
        count: 2
      });
    }

    try {
      const [freshUser, tripsRes] = await Promise.all([
        authService.fetchMe(),
        tripsService.listTrips()
      ]);

      loadedTrips = Array.isArray(tripsRes?.items) ? tripsRes.items : [];

      if (profileStateSlot) {
        clearLoadingState(profileStateSlot);
        profileStateSlot.style.display = 'none';
      }
      setProfileMainVisible(true);
      applyUserToProfileDom(freshUser || currentUser, loadedTrips);
      renderProfileLovedPlaces();
      renderHistory();
    } catch (err) {
      setProfileMainVisible(false);
      if (profileStateSlot) {
        clearLoadingState(profileStateSlot);
        profileStateSlot.style.display = 'block';
        renderErrorState(profileStateSlot, {
          title: 'Không thể tải thông tin tài khoản',
          message: err?.message || 'Không thể kết nối tới máy chủ TripWise. Vui lòng thử lại.',
          onRetry: loadProfileData
        });
      }
    }
  }

  window.__TRIPWISE_PROFILE__ = {
    getUser: () => currentUser,
    reload: loadProfileData,
    renderHistory,
    renderLovedPlaces: renderProfileLovedPlaces,
    openHistory: () => {
      setActiveProfileTab('history');
    }
  };

  loadProfileData();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initProfilePage);
  } else {
    initProfilePage();
  }
}
