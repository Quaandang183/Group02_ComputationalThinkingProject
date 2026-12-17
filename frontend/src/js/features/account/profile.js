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
  const avatarSection = document.querySelector('.profile-avatar-wrapper');
  const identitySection = document.querySelector('.profile-identity-block');
  const statsCard = document.querySelector('.profile-stats-card');
  const menuCard = document.querySelector('.profile-account-menu-card');
  const avatarImg = document.querySelector('.profile-avatar-img');
  const fullNameEl = document.querySelector('.profile-full-name');
  const emailSubEl = document.getElementById('profileEmailText');
  const bioEl = document.querySelector('.profile-bio-text');
  const statTripsEl = document.getElementById('statTripsCount');
  const statLovedEl = document.getElementById('statLovedCount');
  const statCheckinsEl = document.getElementById('statCheckinsCount');
  const historyDescEl = document.getElementById('profileHistoryDesc');
  const prefsDescEl = document.getElementById('profilePrefsDesc');

  // State slot (Loading / Error + Retry)
  let profileStateSlot = document.getElementById('profileApiStateSlot');
  if (!profileStateSlot && scrollContent) {
    profileStateSlot = document.createElement('div');
    profileStateSlot.id = 'profileApiStateSlot';
    profileStateSlot.style.display = 'none';
    scrollContent.insertBefore(profileStateSlot, scrollContent.firstChild);
  }

  // Modals & Controls
  const modalChangeProfile = document.getElementById('modalChangeProfile');
  const editProfileForm = document.getElementById('formEditProfile');
  const inputEmail = document.getElementById('inputProfileEmail');
  const inputFullName = document.getElementById('inputProfileFullName');
  const inputBio = document.getElementById('inputProfileBio');
  const btnSubmitProfile = document.getElementById('btnSubmitEditProfile');
  const editProfileErrorBox = ensureModalErrorBox(modalChangeProfile, 'editProfileErrorBox');

  const prefsModal = document.getElementById('modalPreferences');
  const prefTagBtns = Array.from(document.querySelectorAll('#modalPreferences .plan-tag-btn'));
  const btnSavePrefs = document.getElementById('btnSavePreferences');
  const prefsErrorBox = ensureModalErrorBox(prefsModal, 'prefsErrorBox');

  const langModal = document.getElementById('modalLanguage');
  const selectLang = document.getElementById('selectProfileLanguage');
  const selectCurrency = document.getElementById('selectProfileCurrency');
  const btnSaveLang = document.getElementById('btnSaveLanguage');
  const langErrorBox = ensureModalErrorBox(langModal, 'langErrorBox');

  const historyList = document.getElementById('historyTripsList');
  const filterMonth = document.getElementById('historyFilterMonth');
  const filterYear = document.getElementById('historyFilterYear');
  const btnSortNewest = document.getElementById('btnSortNewest');
  const btnSortOldest = document.getElementById('btnSortOldest');

  const btnConfirmLogout = document.getElementById('btnConfirmLogoutAction');

  let currentUser = getCurrentUser() || (isMockApiEnabled() ? MOCK_USER : null);
  let loadedTrips = null;
  let currentSortOrder = 'newest';

  function openModal(id) {
    setBoxError(editProfileErrorBox, '');
    setBoxError(prefsErrorBox, '');
    setBoxError(langErrorBox, '');
    document.getElementById(id)?.classList.add('active');
  }
  function closeModal(id) {
    document.getElementById(id)?.classList.remove('active');
  }

  function setProfileMainVisible(visible) {
    const val = visible ? '' : 'none';
    if (avatarSection) avatarSection.style.display = val;
    if (identitySection) identitySection.style.display = val;
    if (statsCard) statsCard.style.display = val;
    if (menuCard) menuCard.style.display = val;
  }

  // ---------------------------------------------------------------------------
  // 1. Hydrate User Profile, Preferences & Live Stats
  // ---------------------------------------------------------------------------
  function applyUserToProfileDom(user, tripsList = null) {
    if (!user || typeof user !== 'object') return;
    currentUser = user;

    const displayName = user.full_name || user.name || (isMockApiEnabled() ? 'Linh Nguyễn' : 'Người dùng TripWise');
    const email = user.email || '';
    const avatarUrl = sanitizeImageUrl(user.avatar_url, DEFAULT_AVATAR_URL);
    const bio = typeof user.bio === 'string' && user.bio.trim() ? user.bio.trim() : 'Chưa có mô tả cá nhân';
    const styles = Array.isArray(user.preferences?.travel_styles) ? user.preferences.travel_styles : [];

    if (fullNameEl) fullNameEl.textContent = displayName;
    if (emailSubEl) emailSubEl.textContent = email;
    if (bioEl) bioEl.textContent = bio;
    if (avatarImg) {
      avatarImg.src = avatarUrl;
      avatarImg.alt = displayName;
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

    if (prefsDescEl) {
      prefsDescEl.textContent = styles.length > 0
        ? styles.slice(0, 3).join(' · ') + (styles.length > 3 ? ` (+${styles.length - 3})` : '')
        : 'Khám phá những gợi ý phù hợp';
    }

    if (selectLang && user.preferences?.language) {
      selectLang.value = user.preferences.language;
    }
    if (selectCurrency && user.preferences?.currency) {
      selectCurrency.value = user.preferences.currency;
    }

    const trips = buildSyncedHistoryList(tripsList);
    if (statTripsEl) statTripsEl.textContent = String(trips.length);
    if (historyDescEl) {
      historyDescEl.textContent =
        trips.length > 0 ? `Bạn đã thực hiện ${trips.length} chuyến đi` : 'Bạn chưa có chuyến đi nào';
    }

    const lovedCount = isMockApiEnabled()
      ? document.querySelectorAll('#lovedCardsGrid .loved-card-item').length
      : Number(user.stats?.saved_places || 0);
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
  // 2. Render Synced Trip History (ACTIVE -> itinerary.html, DRAFT -> proposal.html)
  // ---------------------------------------------------------------------------
  function renderHistory() {
    if (!historyList) return;
    const trips = buildSyncedHistoryList(loadedTrips);
    const selMonth = filterMonth ? filterMonth.value : 'all';
    const selYear = filterYear ? filterYear.value : 'all';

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
        return true;
      })
      .sort((a, b) => (currentSortOrder === 'newest' ? b.timestamp - a.timestamp : a.timestamp - b.timestamp));

    historyList.innerHTML = '';

    if (filtered.length === 0) {
      renderEmptyState(historyList, {
        title: 'Không có chuyến đi nào',
        description: 'Không tìm thấy chuyến đi phù hợp với tháng/năm đang lọc.',
        icon: 'compass',
        actionLabel: 'Xem tất cả chuyến đi',
        onAction: () => {
          if (filterMonth) filterMonth.value = 'all';
          if (filterYear) filterYear.value = 'all';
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
  document.getElementById('btnOpenChangeProfile')?.addEventListener('click', () => openModal('modalChangeProfile'));
  document.getElementById('btnOpenHistory')?.addEventListener('click', () => {
    renderHistory();
    openModal('modalHistory');
  });
  document.getElementById('btnStatTrips')?.addEventListener('click', () => {
    renderHistory();
    openModal('modalHistory');
  });
  document.getElementById('btnOpenLovedPlaces')?.addEventListener('click', () => openModal('modalLovedPlaces'));
  document.getElementById('btnStatLoved')?.addEventListener('click', () => openModal('modalLovedPlaces'));
  document.getElementById('btnOpenPreferences')?.addEventListener('click', () => openModal('modalPreferences'));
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

  if (window.location.hash === '#loved-places') openModal('modalLovedPlaces');
  if (window.location.hash === '#history') {
    renderHistory();
    openModal('modalHistory');
  }

  document.querySelectorAll('.btn-loved-filter').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.btn-loved-filter').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      const filter = btn.getAttribute('data-filter');
      document.querySelectorAll('#lovedCardsGrid .loved-card-item').forEach((card) => {
        card.style.display = filter === 'all' || card.getAttribute('data-category') === filter ? 'flex' : 'none';
      });
    });
  });

  // Edit Profile Submit (PUT /api/v1/auth/me) — KHÔNG báo thành công giả khi API lỗi
  editProfileForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    setBoxError(editProfileErrorBox, '');

    const fullName = inputFullName?.value?.trim() || '';
    const email = inputEmail?.value?.trim() || '';
    const bio = inputBio?.value?.trim() || '';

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
      const updated = await authService.updateProfile({ full_name: fullName, email, bio });
      applyUserToProfileDom(updated, loadedTrips);
      closeModal('modalChangeProfile');
      showToast('Đã cập nhật hồ sơ cá nhân thành công!', 'success');
    } catch (err) {
      const msg = err?.message || 'Không thể cập nhật hồ sơ lúc này. Vui lòng thử lại.';
      setBoxError(editProfileErrorBox, msg);
      showToast(msg, 'error');
    } finally {
      setButtonLoading(btnSubmitProfile, false);
    }
  });

  // Travel Preferences Tag Toggle & Save
  prefTagBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const rawText = btn.dataset.prefTag || btn.textContent.replace(/^✓\s*/, '').trim();
      const isSelected = btn.classList.toggle('selected');
      btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
      btn.textContent = isSelected ? `✓ ${rawText}` : rawText;
    });
  });

  btnSavePrefs?.addEventListener('click', async () => {
    setBoxError(prefsErrorBox, '');
    const selectedTags = prefTagBtns
      .filter((b) => b.classList.contains('selected'))
      .map((b) => b.dataset.prefTag || b.textContent.replace(/^✓\s*/, '').trim());

    if (selectedTags.length === 0) {
      setBoxError(prefsErrorBox, 'Vui lòng chọn ít nhất 1 phong cách du lịch yêu thích.');
      return;
    }

    setButtonLoading(btnSavePrefs, true, 'Đang lưu...');
    try {
      const updated = await authService.updateProfile({
        preferences: {
          ...(currentUser?.preferences || {}),
          travel_styles: selectedTags
        }
      });
      applyUserToProfileDom(updated, loadedTrips);
      closeModal('modalPreferences');
      showToast('Đã lưu gu du lịch của bạn!', 'success');
    } catch (err) {
      const msg = err?.message || 'Không thể lưu sở thích lúc này.';
      setBoxError(prefsErrorBox, msg);
      showToast(msg, 'error');
    } finally {
      setButtonLoading(btnSavePrefs, false);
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

  // History Filters & Sort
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
    openHistory: () => {
      renderHistory();
      openModal('modalHistory');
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
