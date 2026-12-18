/**
 * // Đường dẫn: frontend/src/js/features/account/delete-account.js
 * TripWise - Permanent Account Deletion Flow Controller (src/screens/account/delete_account.html)
 * Yêu cầu xác nhận lý do + mật khẩu + đồng ý + nhập từ khóa "XÓA" trước khi mở khóa nút xóa tài khoản,
 * gọi DELETE /api/v1/auth/me (hoặc xóa sạch storage ở Mock Mode) và điều hướng về ../auth/intro.html.
 */

import { authService } from '../../services/auth.service.js';
import { requireAuth } from '../../core/auth-storage.js';
import {
  showToast,
  setButtonLoading,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

function normalizeConfirmKeyword(raw) {
  return String(raw || '')
    .trim()
    .toUpperCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

function isValidConfirmKeyword(raw) {
  const clean = normalizeConfirmKeyword(raw);
  return clean === 'XOA' || clean === 'DELETE';
}

function initDeleteAccountPage() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;

  const form = document.getElementById('deleteAccountForm');
  const reasonInputs = Array.from(document.querySelectorAll('input[name="delete_reason"]'));
  const pwdInput = document.getElementById('delPassword');
  const btnEye = document.getElementById('btnToggleDelPwd');
  const confirmWordInput = document.getElementById('delConfirmWord');
  const consentCheckbox = document.getElementById('delConsent');
  const btnExecute = document.getElementById('btnExecuteDelete');
  const errorBox = document.getElementById('deleteAccountError');

  if (!form || !btnExecute) return;

  function showError(msg) {
    if (!errorBox) return;
    if (!msg) {
      errorBox.style.display = 'none';
      errorBox.textContent = '';
      return;
    }
    errorBox.textContent = msg;
    errorBox.style.display = 'block';
  }

  function getSelectedReason() {
    const checked = reasonInputs.find((r) => r.checked);
    return checked ? checked.value : '';
  }

  function syncReasonSelectionStyles() {
    reasonInputs.forEach((r) => {
      r.closest('.reason-radio-item')?.classList.toggle('is-selected', r.checked);
    });
  }

  function evaluateUnlockState() {
    syncReasonSelectionStyles();
    const hasReason = Boolean(getSelectedReason());
    const hasPassword = Boolean(pwdInput?.value?.trim());
    const hasKeyword = confirmWordInput ? isValidConfirmKeyword(confirmWordInput.value) : true;
    const hasConsent = consentCheckbox ? consentCheckbox.checked : true;

    const canSubmit = hasReason && hasPassword && hasKeyword && hasConsent;
    btnExecute.disabled = !canSubmit;
    btnExecute.classList.toggle('is-locked', !canSubmit);
    btnExecute.setAttribute('aria-disabled', canSubmit ? 'false' : 'true');
    return canSubmit;
  }

  btnEye?.addEventListener('click', () => {
    if (!pwdInput) return;
    pwdInput.type = pwdInput.type === 'password' ? 'text' : 'password';
  });

  reasonInputs.forEach((r) => r.addEventListener('change', () => {
    showError('');
    evaluateUnlockState();
  }));

  pwdInput?.addEventListener('input', () => {
    showError('');
    evaluateUnlockState();
  });

  confirmWordInput?.addEventListener('input', () => {
    showError('');
    evaluateUnlockState();
  });

  consentCheckbox?.addEventListener('change', () => {
    showError('');
    evaluateUnlockState();
  });

  form.removeAttribute('onsubmit');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    showError('');

    if (!getSelectedReason()) {
      showError('Vui lòng chọn lý do bạn muốn xóa tài khoản.');
      return;
    }
    if (!pwdInput?.value?.trim()) {
      showError('Vui lòng nhập mật khẩu hiện tại để xác thực.');
      pwdInput?.focus();
      return;
    }
    if (confirmWordInput && !isValidConfirmKeyword(confirmWordInput.value)) {
      showError('Vui lòng nhập chính xác chữ "XÓA" để mở khóa thao tác xóa vĩnh viễn.');
      confirmWordInput.focus();
      return;
    }
    if (consentCheckbox && !consentCheckbox.checked) {
      showError('Bạn cần tích xác nhận đã hiểu việc xóa vĩnh viễn dữ liệu hành trình.');
      return;
    }

    setButtonLoading(btnExecute, true, 'Đang xóa tài khoản...');
    try {
      await authService.deleteAccount({
        reason: getSelectedReason(),
        password: pwdInput.value
      });
      showToast('Tài khoản và toàn bộ dữ liệu đã được xóa. Đang quay về trang giới thiệu...', 'success', 2400);
      setTimeout(() => {
        window.location.replace('../auth/intro.html');
      }, 500);
    } catch (err) {
      setButtonLoading(btnExecute, false);
      evaluateUnlockState();
      const msg = err?.message || 'Không thể xóa tài khoản lúc này. Vui lòng thử lại.';
      showError(msg);
      showToast(msg, 'error');
    }
  });

  evaluateUnlockState();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initDeleteAccountPage);
  } else {
    initDeleteAccountPage();
  }
}
