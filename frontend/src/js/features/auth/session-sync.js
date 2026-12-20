/**
 * // Đường dẫn: frontend/src/js/features/auth/session-sync.js
 * TripWise - User Session Hydration & Safe Avatar Sync (home.html & subpages)
 */

import { authService } from '../../services/auth.service.js';
import { isMockApiEnabled } from '../../core/config.js';
import {
  getCurrentUser,
  requireAuth,
  sanitizeImageUrl
} from '../../core/auth-storage.js';
import { initGlobalNetworkAndKeyboardGuard } from '../../components/ui-state.js';

const DEFAULT_AVATAR_URL = '../../images/avatars/avatar.png';

export function applyUserToHeaderDom(user) {
  if (!user || typeof user !== 'object') return;

  const displayName = user.full_name || user.name || (isMockApiEnabled() ? 'Linh Nguyễn' : 'Người dùng TripWise');
  const avatarUrl = sanitizeImageUrl(user.avatar_url || user.avatar, DEFAULT_AVATAR_URL);

  document.querySelectorAll('.traveler-name').forEach((el) => {
    el.textContent = displayName;
  });

  document.querySelectorAll('.avatar-ring img').forEach((img) => {
    img.src = avatarUrl;
    img.alt = displayName;
  });
}

async function initSessionSync() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;

  const cachedUser = getCurrentUser();
  if (cachedUser) {
    applyUserToHeaderDom(cachedUser);
  } else if (!isMockApiEnabled()) {
    document.querySelectorAll('.traveler-name').forEach((el) => {
      el.textContent = 'Đang tải...';
    });
  }

  try {
    const freshUser = await authService.fetchMe();
    if (freshUser) {
      applyUserToHeaderDom(freshUser);
    }
  } catch (err) {
    console.warn('[session-sync] Không thể đồng bộ /me:', err?.message || err);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSessionSync);
} else {
  initSessionSync();
}
