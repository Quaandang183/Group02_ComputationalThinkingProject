/**
 * // Đường dẫn: frontend/src/js/features/auth/my-style.js
 * TripWise - Onboarding Travel Style Controller (src/screens/auth/my_style.html)
 */

import { authService } from '../../services/auth.service.js';
import { getCurrentUser, getToken } from '../../core/auth-storage.js';
import { isMockApiEnabled } from '../../core/config.js';
import { setButtonLoading, initGlobalNetworkAndKeyboardGuard } from '../../components/ui-state.js';
import {
  normalizeUserPreferences,
  buildPreferencesPatch
} from './travel-style-prefs.js';

const PENDING_PREFS_KEY = 'tripwise_pw_pending_style_v1';

function initMyStylePage() {
  initGlobalNetworkAndKeyboardGuard();

  const form = document.getElementById('myStyleForm');
  const skipBtn = document.getElementById('btnSkipMyStyle');
  const submitBtn = document.getElementById('btnSubmitMyStyle');
  const styleErrorEl = document.getElementById('myStyleErrorText');
  const apiErrorEl = document.getElementById('myStyleApiError');

  const styleBtns = Array.from(document.querySelectorAll('#myStyleTagsGrid .mystyle-chip'));
  const paceBtns = Array.from(document.querySelectorAll('#myPaceGrid .mystyle-chip'));
  const budgetBtns = Array.from(document.querySelectorAll('#myBudgetGrid .mystyle-chip'));

  if (!form || !submitBtn) return;

  function showStyleError(msg) {
    if (!styleErrorEl) return;
    styleErrorEl.textContent = msg || '';
    styleErrorEl.hidden = !msg;
  }

  function showApiError(msg) {
    if (!apiErrorEl) return;
    apiErrorEl.textContent = msg || '';
    apiErrorEl.hidden = !msg;
  }

  function syncChipCheckLabel(btn, isSelected, useCheckPrefix) {
    const raw = btn.dataset.styleTag || btn.dataset.rawLabel || btn.textContent.replace(/^✓\s*/, '').trim();
    if (!btn.dataset.rawLabel) btn.dataset.rawLabel = raw;
    btn.classList.toggle('selected', isSelected);
    btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
    if (useCheckPrefix) {
      btn.textContent = isSelected ? `✓ ${raw}` : raw;
    }
  }

  // Hydrate existing preferences if user already saved them
  const existingUser = getCurrentUser();
  if (existingUser?.preferences) {
    const prefs = normalizeUserPreferences(existingUser.preferences);
    const activeStyles = new Set(prefs.travel_styles.map((s) => s.toLowerCase()));
    styleBtns.forEach((btn) => {
      const val = btn.dataset.styleTag || '';
      syncChipCheckLabel(btn, activeStyles.has(val.toLowerCase()), true);
    });
    paceBtns.forEach((btn) => {
      syncChipCheckLabel(btn, btn.dataset.pace === prefs.pace, false);
    });
    budgetBtns.forEach((btn) => {
      syncChipCheckLabel(btn, btn.dataset.budget === prefs.daily_budget, true);
    });
  }

  // Group 1: multi-select
  styleBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      showStyleError('');
      showApiError('');
      const next = !btn.classList.contains('selected');
      syncChipCheckLabel(btn, next, true);
    });
  });

  // Group 2: single-select pace
  paceBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      showApiError('');
      paceBtns.forEach((b) => syncChipCheckLabel(b, b === btn, false));
    });
  });

  // Group 3: single-select budget
  budgetBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      showApiError('');
      budgetBtns.forEach((b) => syncChipCheckLabel(b, b === btn, true));
    });
  });

  function getPostOnboardingTarget() {
    if (isMockApiEnabled() || getToken()) {
      return '../trip/home.html';
    }
    return './login.html';
  }

  skipBtn?.addEventListener('click', () => {
    window.location.href = getPostOnboardingTarget();
  });

  let isSubmitting = false;

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (isSubmitting) return;

    showStyleError('');
    showApiError('');

    const selectedStyles = styleBtns
      .filter((b) => b.classList.contains('selected'))
      .map((b) => b.dataset.styleTag || b.dataset.rawLabel || '')
      .filter(Boolean);

    if (selectedStyles.length < 2) {
      showStyleError('Vui lòng chọn ít nhất 2 phong cách yêu thích.');
      return;
    }

    const selectedPace = paceBtns.find((b) => b.classList.contains('selected'))?.dataset.pace || 'moderate';
    const selectedBudget = budgetBtns.find((b) => b.classList.contains('selected'))?.dataset.budget || 'mid_range';

    const curUser = getCurrentUser();
    const nextPrefs = buildPreferencesPatch(curUser?.preferences, {
      travel_styles: selectedStyles,
      pace: selectedPace,
      daily_budget: selectedBudget
    });

    isSubmitting = true;
    setButtonLoading(submitBtn, true, 'Đang lưu gu du lịch...');

    try {
      if (isMockApiEnabled() || getToken()) {
        await authService.updateProfile({
          ...(curUser?.full_name ? { full_name: curUser.full_name } : {}),
          ...(curUser?.email ? { email: curUser.email } : {}),
          preferences: nextPrefs
        });
        window.location.href = '../trip/home.html';
      } else {
        try {
          sessionStorage.setItem(PENDING_PREFS_KEY, JSON.stringify(nextPrefs));
        } catch {
          // Ignore storage error
        }
        window.location.href = './login.html';
      }
    } catch (err) {
      showApiError(err?.message || 'Không thể lưu gu du lịch lúc này. Vui lòng thử lại.');
    } finally {
      isSubmitting = false;
      setButtonLoading(submitBtn, false, 'Hoàn tất & Khám phá');
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initMyStylePage);
} else {
  initMyStylePage();
}
