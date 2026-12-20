/**
 * // Đường dẫn: frontend/src/js/features/trips/group-invite.js
 * TripWise - Group Invite & Join UI Controller (Offline QR via `qrcode`, Copy Link, Native Share, Deep Link ?join_code=)
 * Gắn trực tiếp vào itinerary.html và home.html.
 */

import QRCode from 'qrcode';
import { isMockApiEnabled } from '../../core/config.js';
import { escapeHtml, sanitizeImageUrl } from '../../core/auth-storage.js';
import { groupService } from '../../services/group.service.js';
import { tripsService } from '../../services/trips.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../../services/mock-data.js';
import { shareContent } from '../../native/share.js';
import { setButtonLoading } from '../../components/ui-state.js';

const FALLBACK_AVATAR = '../../images/avatars/avatar.png';
const QR_PLACEHOLDER_SRC =
  'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%22168%22 height=%22168%22 viewBox=%220 0 168 168%22%3E%3Crect width=%22168%22 height=%22168%22 fill=%22%23f5f8f3%22 rx=%228%22/%3E%3C/svg%3E';
const AVATAR_TONES = ['#D85A2B', '#162844', '#EC7B46', '#2E5077', '#8B6038'];

function getMemberInitials(fullName) {
  const parts = String(fullName || 'TW').trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return 'TW';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function renderMemberAvatarHtml(member, className, index = 0) {
  const name = member?.full_name || 'Thành viên';
  const url = String(member?.avatar_url || '').trim();
  if (url) {
    return `<img src="${escapeHtml(url)}" alt="${escapeHtml(name)}" class="${className}" onerror="this.src='${FALLBACK_AVATAR}'">`;
  }
  const tone = AVATAR_TONES[index % AVATAR_TONES.length];
  return `<span class="${className} ${className}-initials" style="background:${tone};" title="${escapeHtml(name)}" aria-label="${escapeHtml(name)}">${escapeHtml(getMemberInitials(name))}</span>`;
}

function getActiveTripContext() {
  const params = new URLSearchParams(window.location.search);
  const urlTripId = params.get('trip_id') || '';
  const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);
  return {
    tripId: urlTripId || active?.trip_id || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE.trip_id : ''),
    title: active?.title || 'Chuyến đi TripWise'
  };
}

function ensureGroupModalDom() {
  let modal = document.getElementById('twGroupInviteModal');
  if (modal) return modal;

  modal = document.createElement('div');
  modal.id = 'twGroupInviteModal';
  modal.className = 'tw-group-modal-backdrop';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-hidden', 'true');
  modal.setAttribute('aria-labelledby', 'twGroupModalHeading');

  modal.innerHTML = `
    <div class="tw-group-sheet">
      <div class="tw-group-sheet-handle" aria-hidden="true"></div>
      <div class="tw-group-sheet-header">
        <div>
          <h2 class="tw-group-sheet-title" id="twGroupModalHeading">Bạn đồng hành</h2>
          <p class="tw-group-sheet-sub" id="twGroupTripSubtitle">Cùng lập kế hoạch &amp; đồng bộ lịch trình</p>
        </div>
        <button type="button" class="tw-group-close-btn" id="btnCloseGroupModal" aria-label="Đóng hộp thoại">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      </div>

      <div class="tw-group-tabs" role="tablist">
        <button type="button" class="tw-group-tab active" id="tabGroupInvite" data-group-tab="invite" role="tab" aria-selected="true">Mời thành viên</button>
        <button type="button" class="tw-group-tab" id="tabGroupJoin" data-group-tab="join" role="tab" aria-selected="false">Tham gia nhóm</button>
      </div>

      <div class="tw-group-sheet-body">
        <!-- TAB 1: MỜI THÀNH VIÊN -->
        <div class="tw-group-pane active" id="paneGroupInvite" role="tabpanel">
          <div class="tw-qr-card">
            <div class="tw-qr-frame">
              <img id="twGroupQrImg" class="tw-qr-img" src="${QR_PLACEHOLDER_SRC}" alt="Mã QR mời thành viên nhóm TripWise" width="168" height="168">
            </div>
            <div class="tw-code-badge-row">
              <span class="tw-code-label">Mã mời ngắn</span>
              <strong class="tw-code-value" id="twGroupInviteCode">TW-DL88</strong>
            </div>
            <p class="tw-invite-link-preview" id="twGroupInviteLinkText"></p>
            <div class="tw-qr-actions-row">
              <button type="button" class="tw-btn-outline" id="btnGroupCopyLink">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">
                  <rect width="14" height="14" x="8" y="8" rx="2" ry="2"></rect>
                  <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"></path>
                </svg>
                <span id="lblGroupCopyLink">Sao chép Link</span>
              </button>
              <button type="button" class="tw-btn-primary" id="btnGroupNativeShare">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">
                  <circle cx="18" cy="5" r="3"></circle>
                  <circle cx="6" cy="12" r="3"></circle>
                  <circle cx="18" cy="19" r="3"></circle>
                  <line x1="8.59" y1="13.51" x2="15.42" y2="17.49"></line>
                  <line x1="15.41" y1="6.51" x2="8.59" y2="10.49"></line>
                </svg>
                <span>Chia sẻ ngay</span>
              </button>
            </div>
            <div class="tw-group-feedback" id="twInviteFeedback" role="status" aria-live="polite"></div>
          </div>

          <div class="tw-members-section">
            <div class="tw-members-header">
              <span class="tw-members-title">Thành viên chuyến đi</span>
              <span class="tw-members-count-pill" id="twModalMembersCount">0 thành viên</span>
            </div>
            <div class="tw-members-list" id="twGroupMembersList"></div>
          </div>
        </div>

        <!-- TAB 2: THAM GIA NHÓM -->
        <div class="tw-group-pane" id="paneGroupJoin" role="tabpanel">
          <div class="tw-join-card">
            <label for="inputJoinInviteCode" class="tw-join-label">Nhập mã mời chuyến đi</label>
            <p class="tw-join-hint">Nhập mã ngắn do trưởng nhóm chia sẻ (VD: <strong>TW-DL88</strong>) để đồng bộ lịch trình và check-in cùng nhau.</p>
            <input type="text" id="inputJoinInviteCode" class="tw-join-input" placeholder="VD: TW-DL88" maxlength="16" autocomplete="off">
            <div class="tw-group-feedback" id="twJoinFeedback" role="alert" aria-live="polite"></div>
            <button type="button" class="tw-btn-primary tw-btn-full" id="btnSubmitJoinCode">
              <span>Xác nhận tham gia nhóm</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  `;

  const host = document.querySelector('.app-container') || document.body;
  host.appendChild(modal);
  return modal;
}

function initGroupInviteFeature() {
  const modal = ensureGroupModalDom();
  const btnClose = document.getElementById('btnCloseGroupModal');
  const tabInvite = document.getElementById('tabGroupInvite');
  const tabJoin = document.getElementById('tabGroupJoin');
  const paneInvite = document.getElementById('paneGroupInvite');
  const paneJoin = document.getElementById('paneGroupJoin');

  const tripSubEl = document.getElementById('twGroupTripSubtitle');
  const qrImgEl = document.getElementById('twGroupQrImg');
  const codeValEl = document.getElementById('twGroupInviteCode');
  const linkPreviewEl = document.getElementById('twGroupInviteLinkText');
  const btnCopyLink = document.getElementById('btnGroupCopyLink');
  const lblCopyLink = document.getElementById('lblGroupCopyLink');
  const btnNativeShare = document.getElementById('btnGroupNativeShare');
  const inviteFeedbackEl = document.getElementById('twInviteFeedback');
  const modalMembersCountEl = document.getElementById('twModalMembersCount');
  const modalMembersListEl = document.getElementById('twGroupMembersList');

  const inputJoinCode = document.getElementById('inputJoinInviteCode');
  const joinFeedbackEl = document.getElementById('twJoinFeedback');
  const btnSubmitJoin = document.getElementById('btnSubmitJoinCode');

  // Inline bar on itinerary.html & Join button on home.html
  const itinGroupBar = document.getElementById('itineraryGroupBar');
  const itinAvatarsWrap = document.getElementById('itineraryGroupAvatars');
  const itinMembersCount = document.getElementById('itineraryGroupCountLabel');
  const btnOpenGroupInvite = document.getElementById('btnOpenGroupInvite');
  const btnHomeJoinGroup = document.getElementById('btnHomeJoinGroup');

  let currentInviteData = null;

  function setFeedback(el, msg, variant = 'success') {
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      el.className = 'tw-group-feedback';
      el.style.display = 'none';
      return;
    }
    el.textContent = msg;
    el.className = `tw-group-feedback is-${variant}`;
    el.style.display = 'block';
  }

  function switchTab(tabName) {
    const isJoin = tabName === 'join';
    tabInvite?.classList.toggle('active', !isJoin);
    tabJoin?.classList.toggle('active', isJoin);
    tabInvite?.setAttribute('aria-selected', !isJoin ? 'true' : 'false');
    tabJoin?.setAttribute('aria-selected', isJoin ? 'true' : 'false');
    paneInvite?.classList.toggle('active', !isJoin);
    paneJoin?.classList.toggle('active', isJoin);
  }

  function renderMemberAvatarsBar(members) {
    const list = Array.isArray(members) ? members : [];
    if (itinMembersCount) {
      itinMembersCount.textContent = `${list.length} thành viên`;
    }
    if (itinAvatarsWrap) {
      const visible = list.slice(0, 4);
      const extra = list.length - visible.length;
      itinAvatarsWrap.innerHTML =
        visible
          .map((m, idx) => renderMemberAvatarHtml(m, 'itin-group-avatar', idx))
          .join('') +
        (extra > 0 ? `<span class="itin-group-avatar-extra">+${extra}</span>` : '');
    }
  }

  function renderMembersListInModal(members) {
    const list = Array.isArray(members) ? members : [];
    if (modalMembersCountEl) {
      modalMembersCountEl.textContent = `${list.length} thành viên`;
    }
    if (modalMembersListEl) {
      modalMembersListEl.innerHTML = list
        .map(
          (m, idx) => `
          <div class="tw-member-row">
            ${renderMemberAvatarHtml(m, 'tw-member-avatar', idx)}
            <div class="tw-member-info">
              <div class="tw-member-name">${escapeHtml(m.full_name)}</div>
              <div class="tw-member-role">${m.role === 'OWNER' ? 'Trưởng nhóm' : 'Thành viên'}</div>
            </div>
            <span class="tw-member-pill ${m.role === 'OWNER' ? 'is-owner' : ''}">${m.role === 'OWNER' ? 'OWNER' : 'MEMBER'}</span>
          </div>
        `
        )
        .join('');
    }
    renderMemberAvatarsBar(list);
  }

  async function hydrateInviteTab() {
    const { tripId, title } = getActiveTripContext();
    if (tripSubEl) tripSubEl.textContent = title;

    try {
      const invite = await groupService.createOrGetInvite(tripId);
      currentInviteData = invite;

      if (codeValEl) codeValEl.textContent = invite.invite_code || 'TW-DL88';
      if (linkPreviewEl) linkPreviewEl.textContent = invite.invite_link || '';

      // Render offline QR code as PNG dataURL using local `qrcode` package
      if (qrImgEl) {
        const qrPayload = invite.invite_link || `tripwise://join/${invite.invite_code}`;
        const dataUrl = await QRCode.toDataURL(qrPayload, {
          width: 220,
          margin: 1,
          color: { dark: '#162844', light: '#FFFFFF' }
        });
        qrImgEl.src = dataUrl;
      }

      renderMembersListInModal(invite.members || []);
    } catch (err) {
      setFeedback(inviteFeedbackEl, err?.message || 'Không thể tạo mã mời lúc này.', 'error');
    }
  }

  async function openGroupModal(initialTab = 'invite', prefillCode = '') {
    setFeedback(inviteFeedbackEl, '');
    setFeedback(joinFeedbackEl, '');
    switchTab(initialTab);

    if (prefillCode && inputJoinCode) {
      inputJoinCode.value = String(prefillCode).trim().toUpperCase();
    }

    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';

    await hydrateInviteTab();

    if (initialTab === 'join' && inputJoinCode) {
      setTimeout(() => inputJoinCode.focus(), 120);
    }
  }

  function closeGroupModal() {
    modal.classList.remove('open');
    modal.setAttribute('aria-hidden', 'true');
    document.body.style.overflow = '';
  }

  // Event Listeners
  tabInvite?.addEventListener('click', () => switchTab('invite'));
  tabJoin?.addEventListener('click', () => switchTab('join'));
  btnClose?.addEventListener('click', closeGroupModal);
  modal.addEventListener('click', (e) => {
    if (e.target === modal) closeGroupModal();
  });

  btnOpenGroupInvite?.addEventListener('click', (e) => {
    e.stopPropagation();
    openGroupModal('invite');
  });
  if (itinGroupBar) {
    itinGroupBar.style.cursor = 'pointer';
    itinGroupBar.addEventListener('click', () => openGroupModal('invite'));
  }
  btnHomeJoinGroup?.addEventListener('click', () => openGroupModal('join'));

  // Copy Link Button
  btnCopyLink?.addEventListener('click', async () => {
    const link = currentInviteData?.invite_link || `https://tripwise.app/join/${currentInviteData?.invite_code || 'TW-DL88'}`;
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(link);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (!copied) {
      const res = await shareContent({ title: 'TripWise', text: link, url: link });
      copied = Boolean(res?.success);
    }

    if (lblCopyLink) {
      lblCopyLink.textContent = 'Đã sao chép!';
      setTimeout(() => {
        lblCopyLink.textContent = 'Sao chép Link';
      }, 2200);
    }
    setFeedback(inviteFeedbackEl, `Đã sao chép link mời nhóm (${currentInviteData?.invite_code || 'TW-DL88'})!`, 'success');
  });

  // Native Share Button via share.js
  btnNativeShare?.addEventListener('click', async () => {
    const code = currentInviteData?.invite_code || 'TW-DL88';
    const url = currentInviteData?.invite_link || `https://tripwise.app/join/${code}`;
    const { title } = getActiveTripContext();
    const res = await shareContent({
      title: `Tham gia chuyến đi ${title} cùng TripWise`,
      text: `Nhập mã mời ${code} để cùng xem và check-in lịch trình ${title} trên TripWise!`,
      url
    });
    if (res.success) {
      const msg =
        res.method === 'native'
          ? 'Đã mở hộp thoại chia sẻ thành công!'
          : `Thiết bị đã sao chép link mời (${code}) vào bộ nhớ tạm!`;
      setFeedback(inviteFeedbackEl, msg, 'success');
    } else {
      setFeedback(inviteFeedbackEl, 'Đã hủy chia sẻ.', 'info');
    }
  });

  // Join Group Submit
  btnSubmitJoin?.addEventListener('click', async () => {
    const code = (inputJoinCode?.value || '').trim().toUpperCase();
    if (!code) {
      setFeedback(joinFeedbackEl, 'Vui lòng nhập mã mời nhóm (ví dụ: TW-DL88).', 'error');
      inputJoinCode?.focus();
      return;
    }

    setButtonLoading(btnSubmitJoin, true, 'Đang tham gia...');
    setFeedback(joinFeedbackEl, '');

    try {
      const result = await groupService.joinTripByCode(code);
      renderMembersListInModal(result.members || []);
      const statusMsg = result.already_member
        ? `Bạn đã là thành viên chuyến đi "${result.trip_summary?.title || 'TripWise'}" (${result.members.length} thành viên).`
        : `Tham gia nhóm thành công! Đã đồng bộ chuyến đi "${result.trip_summary?.title || 'TripWise'}" (${result.members.length} thành viên).`;

      setFeedback(joinFeedbackEl, statusMsg, 'success');
      setFeedback(inviteFeedbackEl, statusMsg, 'success');

      // Chuyển sang tab Mời thành viên để thấy ngay danh sách thành viên vừa cập nhật
      setTimeout(() => {
        switchTab('invite');
      }, 650);
    } catch (err) {
      setFeedback(joinFeedbackEl, err?.message || 'Không thể tham gia nhóm với mã này.', 'error');
    } finally {
      setButtonLoading(btnSubmitJoin, false);
    }
  });

  function syncMembersFromTrip(trip) {
    if (Array.isArray(trip?.members) && trip.members.length > 0) {
      renderMemberAvatarsBar(trip.members);
      return;
    }
    const targetTripId = trip?.trip_id || getActiveTripContext().tripId;
    if (!targetTripId) {
      renderMemberAvatarsBar([]);
      return;
    }
    const members = groupService.getTripMembers(targetTripId);
    renderMemberAvatarsBar(members);
  }

  // Initial render of inline member avatars on itinerary.html / budget.html
  const activeTripOnInit = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip();
  syncMembersFromTrip(activeTripOnInit);

  // Sync member avatars immediately when itinerary renders or user switches trips
  document.addEventListener('tripwise:itinerary-rendered', (e) => {
    if (e.detail?.trip) {
      syncMembersFromTrip(e.detail.trip);
    }
  });

  document.addEventListener('tripwise:trip-updated', (e) => {
    syncMembersFromTrip(e.detail?.trip);
  });

  // Auto-detect ?join_code=... deep link on home.html / itinerary.html
  const params = new URLSearchParams(window.location.search);
  const joinCodeParam = params.get('join_code');
  if (joinCodeParam && joinCodeParam.trim()) {
    openGroupModal('join', joinCodeParam.trim());
  }

  window.__TRIPWISE_GROUP__ = {
    openModal: openGroupModal,
    closeModal: closeGroupModal
  };
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initGroupInviteFeature);
} else {
  initGroupInviteFeature();
}
