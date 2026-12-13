/**
 * // Đường dẫn: frontend/src/js/features/account/profile.js
 * TripWise - Account Profile, Preferences, Synced Trip History & Logout Controller
 * Kết nối trực tiếp authService (GET/PUT /api/v1/auth/me) và tripsService (Lịch sử chuyến đi ACTIVE/DRAFT/COMPLETED).
 */

import { authService } from '../../services/auth.service.js';
import { getCurrentUser } from '../../core/auth-storage.js';
import { tripsService, TRIP_STORAGE_KEYS } from '../../services/trips.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE, MOCK_USER } from '../../services/mock-data.js';
import {
  renderEmptyState,
  showToast,
  setButtonLoading,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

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
    Object.values(store).forEach((tripMap) => {
      if (!tripMap || typeof tripMap !== 'object') return;
      Object.values(tripMap).forEach((rec) => {
        if (rec?.user_checked_in) total += 1;
      });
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

function buildSyncedHistoryList() {
  const draft = tripsService.getCurrentDraftTrip();
  const active = tripsService.getActiveTrip();
  const rawHistory = tripsService.getTripsHistory();
  const seen = new Set();
  const combined = [];

  const pushNormalized = (item) => {
    if (!item || typeof item !== 'object') return;
    const id = item.trip_id || item.title;
    if (!id || seen.has(id)) return;
    seen.add(id);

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
          : Math.max(4, (Number(item.days_count) || 3) * 2);

    combined.push({
      trip_id: item.trip_id || '',
      status: String(item.status || 'ACTIVE').toUpperCase(),
      title: item.title || 'Chuyến đi TripWise',
      location: item.destination || 'Việt Nam',
      date: dateRange,
      month: start.m,
      year: start.y,
      places: `${stopsCount} địa điểm`,
      timestamp: start.y * 10000 + start.m * 100 + start.d,
      raw: item
    });
  };

  if (draft && draft.status === 'DRAFT') {
    pushNormalized(draft);
  }
  pushNormalized(active || MOCK_APPLIED_TRIP_ACTIVE);
  for (const h of rawHistory) {
    pushNormalized(h);
  }

  return combined;
}

function initProfilePage() {
  initGlobalNetworkAndKeyboardGuard();

  // Identity DOM
  const avatarImg = document.querySelector('.profile-avatar-img');
  const fullNameEl = document.querySelector('.profile-full-name');
  const emailSubEl = document.getElementById('profileEmailText');
  const bioEl = document.querySelector('.profile-bio-text');
  const statTripsEl = document.getElementById('statTripsCount');
  const statLovedEl = document.getElementById('statLovedCount');
  const statCheckinsEl = document.getElementById('statCheckinsCount');
  const historyDescEl = document.getElementById('profileHistoryDesc');
  const prefsDescEl = document.getElementById('profilePrefsDesc');

  // Modals & Controls
  const editProfileForm = document.getElementById('formEditProfile');
  const inputEmail = document.getElementById('inputProfileEmail');
  const inputFullName = document.getElementById('inputProfileFullName');
  const inputBio = document.getElementById('inputProfileBio');
  const btnSubmitProfile = document.getElementById('btnSubmitEditProfile');

  const prefsModal = document.getElementById('modalPreferences');
  const prefTagBtns = Array.from(document.querySelectorAll('#modalPreferences .plan-tag-btn'));
  const btnSavePrefs = document.getElementById('btnSavePreferences');

  const selectLang = document.getElementById('selectProfileLanguage');
  const selectCurrency = document.getElementById('selectProfileCurrency');
  const btnSaveLang = document.getElementById('btnSaveLanguage');

  const historyList = document.getElementById('historyTripsList');
  const filterMonth = document.getElementById('historyFilterMonth');
  const filterYear = document.getElementById('historyFilterYear');
  const btnSortNewest = document.getElementById('btnSortNewest');
  const btnSortOldest = document.getElementById('btnSortOldest');

  const btnConfirmLogout = document.getElementById('btnConfirmLogoutAction');

  let currentUser = getCurrentUser() || MOCK_USER;
  let currentSortOrder = 'newest';

  function openModal(id) {
    document.getElementById(id)?.classList.add('active');
  }
  function closeModal(id) {
    document.getElementById(id)?.classList.remove('active');
  }

  // ---------------------------------------------------------------------------
  // 1. Hydrate User Profile, Preferences & Live Stats
  // ---------------------------------------------------------------------------
  function applyUserToProfileDom(user) {
    if (!user || typeof user !== 'object') return;
    currentUser = user;

    const displayName = user.full_name || user.name || 'Linh Nguyễn';
    const email = user.email || 'linh.nguyen@tripwise.vn';
    const avatarUrl = user.avatar_url || '../../images/avatars/avatar.png';
    const bio = user.bio || 'Yêu thiên nhiên và văn hóa';
    const styles = Array.isArray(user.preferences?.travel_styles) && user.preferences.travel_styles.length > 0
      ? user.preferences.travel_styles
      : ['Thiên nhiên', 'Văn hóa'];

    if (fullNameEl) fullNameEl.textContent = displayName;
    if (emailSubEl) emailSubEl.textContent = email;
    if (bioEl) bioEl.textContent = bio;
    if (avatarImg) {
      avatarImg.src = avatarUrl;
      avatarImg.alt = displayName;
    }

    // Form chỉnh sửa hồ sơ
    if (inputEmail) inputEmail.value = email;
    if (inputFullName) inputFullName.value = displayName;
    if (inputBio) inputBio.value = bio;

    // Sở thích du lịch tags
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

    // Ngôn ngữ & tiền tệ
    if (selectLang && user.preferences?.language) {
      selectLang.value = user.preferences.language;
    }
    if (selectCurrency && user.preferences?.currency) {
      selectCurrency.value = user.preferences.currency;
    }

    // Thống kê thực tế (Số chuyến đi + Yêu thích + Điểm check-in)
    const trips = buildSyncedHistoryList();
    if (statTripsEl) statTripsEl.textContent = String(trips.length);
    if (historyDescEl) historyDescEl.textContent = `Bạn đã thực hiện ${trips.length} chuyến đi`;

    const lovedCount = document.querySelectorAll('#lovedCardsGrid .loved-card-item').length;
    if (statLovedEl && lovedCount > 0) {
      statLovedEl.textContent = String(lovedCount);
    }

    const liveCheckins = countUserCheckins();
    const displayCheckins = liveCheckins > 0 ? liveCheckins : Number(user.stats?.checkins || user.stats?.checked_in_places || 6);
    if (statCheckinsEl) {
      statCheckinsEl.textContent = String(displayCheckins);
    }
  }

  // ---------------------------------------------------------------------------
  // 2. Render Synced Trip History (ACTIVE -> itinerary.html, DRAFT -> proposal.html)
  // ---------------------------------------------------------------------------
  function renderHistory() {
    if (!historyList) return;
    const trips = buildSyncedHistoryList();
    const selMonth = filterMonth ? filterMonth.value : 'all';
    const selYear = filterYear ? filterYear.value : 'all';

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

  // Loved places filter tabs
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

  // Edit Profile Submit (PUT /api/v1/auth/me + local sync)
  editProfileForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fullName = inputFullName?.value?.trim() || '';
    const email = inputEmail?.value?.trim() || '';
    const bio = inputBio?.value?.trim() || '';

    if (!fullName) {
      showToast('Vui lòng nhập họ và tên của bạn.', 'warning');
      inputFullName?.focus();
      return;
    }
    if (!email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      showToast('Vui lòng nhập địa chỉ email hợp lệ.', 'warning');
      inputEmail?.focus();
      return;
    }

    setButtonLoading(btnSubmitProfile, true, 'Đang lưu...');
    try {
      const updated = await authService.updateProfile({ full_name: fullName, email, bio });
      applyUserToProfileDom(updated);
      closeModal('modalChangeProfile');
      showToast('Đã cập nhật hồ sơ cá nhân thành công!', 'success');
    } catch (err) {
      showToast(err?.message || 'Không thể cập nhật hồ sơ lúc này.', 'error');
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
    const selectedTags = prefTagBtns
      .filter((b) => b.classList.contains('selected'))
      .map((b) => b.dataset.prefTag || b.textContent.replace(/^✓\s*/, '').trim());

    if (selectedTags.length === 0) {
      showToast('Vui lòng chọn ít nhất 1 phong cách du lịch yêu thích.', 'warning');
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
      applyUserToProfileDom(updated);
      closeModal('modalPreferences');
      showToast('Đã lưu gu du lịch của bạn!', 'success');
    } catch (err) {
      showToast(err?.message || 'Không thể lưu sở thích lúc này.', 'error');
    } finally {
      setButtonLoading(btnSavePrefs, false);
    }
  });

  // Language & Currency Save
  btnSaveLang?.addEventListener('click', async () => {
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
      applyUserToProfileDom(updated);
      closeModal('modalLanguage');
      showToast('Đã lưu cài đặt ngôn ngữ & tiền tệ.', 'success');
    } catch (err) {
      showToast(err?.message || 'Không thể lưu cài đặt lúc này.', 'error');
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

  // Logout Confirmation
  btnConfirmLogout?.addEventListener('click', async () => {
    setButtonLoading(btnConfirmLogout, true, 'Đang đăng xuất...');
    await authService.logout();
    window.location.replace('../auth/login.html');
  });

  // Expose QA debug handle
  window.__TRIPWISE_PROFILE__ = {
    getUser: () => currentUser,
    renderHistory,
    openHistory: () => {
      renderHistory();
      openModal('modalHistory');
    }
  };

  // Bootstrap Hydration
  applyUserToProfileDom(currentUser);
  renderHistory();

  (async () => {
    try {
      const fresh = await authService.fetchMe();
      if (fresh) {
        applyUserToProfileDom(fresh);
        renderHistory();
      }
    } catch (err) {
      console.warn('[account/profile.js] Giữ nguyên cache hồ sơ cục bộ:', err?.message || err);
    }
  })();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initProfilePage);
  } else {
    initProfilePage();
  }
}
