/**
 * // Đường dẫn: frontend/src/js/features/auth/session-sync.js
 * TripWise - User Session Hydration & Profile/Logout Sync (home.html & profile.html)
 */

import { authService } from '../../services/auth.service.js';
import { getCurrentUser, updateStoredUser } from '../../core/auth-storage.js';
import '../../core/config.js';
import { initGlobalNetworkAndKeyboardGuard, showToast } from '../../components/ui-state.js';

function applyUserToDom(user) {
  if (!user || typeof user !== 'object') return;

  const displayName = user.full_name || user.name || 'Linh Nguyễn';
  const email = user.email || 'linh.nguyen@tripwise.vn';
  const avatarUrl = user.avatar_url || user.avatar || '../../images/avatars/avatar.png';
  const bio = user.bio || user.preferences?.dietary_notes || '';

  // 1. Đồng bộ Header trên home.html (và các trang có .traveler-header)
  document.querySelectorAll('.traveler-name').forEach((el) => {
    el.textContent = displayName;
  });

  document.querySelectorAll('.avatar-ring img').forEach((img) => {
    img.src = avatarUrl;
    img.alt = displayName;
  });

  // 2. Đồng bộ màn hình profile.html
  const profileNameEl = document.querySelector('.profile-full-name');
  if (profileNameEl) {
    profileNameEl.textContent = displayName;
  }

  const profileAvatarEl = document.querySelector('.profile-avatar-img');
  if (profileAvatarEl) {
    profileAvatarEl.src = avatarUrl;
    profileAvatarEl.alt = displayName;
  }

  const profileBioEl = document.querySelector('.profile-bio-text');
  if (profileBioEl && user.bio) {
    profileBioEl.textContent = user.bio;
  }

  // 3. Đồng bộ form Chỉnh sửa hồ sơ (#modalChangeProfile)
  const editProfileForm = document.querySelector('#modalChangeProfile .profile-form-body');
  if (editProfileForm) {
    const emailField = editProfileForm.querySelector('input[type="email"]');
    const nameField = editProfileForm.querySelector('input[type="text"]');
    const bioField = editProfileForm.querySelector('textarea');
    if (emailField) emailField.value = email;
    if (nameField) nameField.value = displayName;
    if (bioField && bio) bioField.value = bio;
  }
}

function bindProfileActions() {
  // Đồng bộ lưu thay đổi hồ sơ cục bộ vào localStorage
  const editProfileForm = document.querySelector('#modalChangeProfile .profile-form-body');
  if (editProfileForm) {
    editProfileForm.addEventListener('submit', (e) => {
      e.preventDefault();
      const emailField = editProfileForm.querySelector('input[type="email"]');
      const nameField = editProfileForm.querySelector('input[type="text"]');
      const bioField = editProfileForm.querySelector('textarea');
      const updated = updateStoredUser({
        email: emailField?.value?.trim() || undefined,
        full_name: nameField?.value?.trim() || undefined,
        bio: bioField?.value?.trim() || undefined
      });
      applyUserToDom(updated);
      document.getElementById('modalChangeProfile')?.classList.remove('active');
      showToast('Đã lưu thay đổi hồ sơ cá nhân.', 'success', 2200);
    });
  }

  // Đồng bộ nút Xác nhận đăng xuất trên profile.html -> xóa sạch session và điều hướng đúng ../auth/login.html
  const confirmLogoutBtn = document.getElementById('btnConfirmLogoutAction');
  if (confirmLogoutBtn) {
    const cleanBtn = confirmLogoutBtn.cloneNode(true);
    confirmLogoutBtn.parentNode.replaceChild(cleanBtn, confirmLogoutBtn);
    cleanBtn.addEventListener('click', async () => {
      await authService.logout();
      window.location.replace('../auth/login.html');
    });
  }
}

async function initSessionSync() {
  initGlobalNetworkAndKeyboardGuard();
  // Render ngay từ cache localStorage để tránh giật chữ
  const cachedUser = getCurrentUser();
  if (cachedUser) {
    applyUserToDom(cachedUser);
  }

  bindProfileActions();

  // Gọi GET /api/v1/auth/me (tự động hỗ trợ Mock Mode hoặc FastAPI thật)
  try {
    const freshUser = await authService.fetchMe();
    if (freshUser) {
      applyUserToDom(freshUser);
    }
  } catch (err) {
    console.warn('[session-sync] Không thể đồng bộ /me, giữ nguyên dữ liệu cục bộ:', err?.message || err);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSessionSync);
} else {
  initSessionSync();
}
