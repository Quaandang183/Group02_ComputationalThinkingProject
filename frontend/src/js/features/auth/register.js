/**
 * // Đường dẫn: frontend/src/js/features/auth/register.js
 * TripWise - Register Screen Controller (src/screens/auth/register.html)
 */

import { authService } from '../../services/auth.service.js';
import {
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const REGISTER_DRAFT_KEY = 'tripwise_register_draft_v1';

function saveRegisterDraft({ fullName, email, bio, termsChecked }) {
  if (typeof sessionStorage === 'undefined') return;
  try {
    sessionStorage.setItem(
      REGISTER_DRAFT_KEY,
      JSON.stringify({
        full_name: fullName || '',
        email: email || '',
        bio: bio || '',
        terms_checked: Boolean(termsChecked)
      })
    );
  } catch {
    // Ignore storage quota errors
  }
}

function readRegisterDraft() {
  if (typeof sessionStorage === 'undefined') return null;
  try {
    const raw = sessionStorage.getItem(REGISTER_DRAFT_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function clearRegisterDraft() {
  if (typeof sessionStorage === 'undefined') return;
  try {
    sessionStorage.removeItem(REGISTER_DRAFT_KEY);
  } catch {
    // Ignore storage errors
  }
}

function createFeedbackBanner(form, beforeEl) {
  let banner = document.getElementById('authFeedbackBanner');
  if (banner) return banner;

  banner = document.createElement('div');
  banner.id = 'authFeedbackBanner';
  banner.setAttribute('role', 'alert');
  banner.setAttribute('aria-live', 'polite');
  Object.assign(banner.style, {
    display: 'none',
    padding: '10px 14px',
    borderRadius: '12px',
    fontSize: '13px',
    lineHeight: '1.45',
    fontWeight: '500',
    marginTop: '4px',
    backgroundColor: '#FEF2F2',
    border: '1px solid #FECACA',
    color: '#B91C1C'
  });

  if (beforeEl && beforeEl.parentNode === form) {
    form.insertBefore(banner, beforeEl);
  } else {
    form.appendChild(banner);
  }
  return banner;
}

function showBanner(banner, message, isSuccess = false) {
  if (!banner) return;
  banner.textContent = message;
  banner.style.display = 'block';
  if (isSuccess) {
    banner.style.backgroundColor = '#ECFDF5';
    banner.style.borderColor = '#A7F3D0';
    banner.style.color = '#065F46';
  } else {
    banner.style.backgroundColor = '#FEF2F2';
    banner.style.borderColor = '#FECACA';
    banner.style.color = '#B91C1C';
  }
}

function hideBanner(banner) {
  if (!banner) return;
  banner.style.display = 'none';
  banner.textContent = '';
}

function setSubmitLoading(btn, isLoading, defaultLabel = 'Đăng ký tài khoản') {
  setButtonLoading(btn, isLoading, isLoading ? 'Đang tạo tài khoản...' : defaultLabel);
}

function initRegisterPage() {
  initGlobalNetworkAndKeyboardGuard();
  const form = document.getElementById('registerForm');
  const nameInput = document.getElementById('reg-name');
  const emailInput = document.getElementById('reg-email');
  const pwdInput = document.getElementById('reg-pwd');
  const confirmPwdInput = document.getElementById('reg-confirm-pwd');
  const bioInput = document.getElementById('reg-bio');
  const termsCheckbox = document.getElementById('reg-terms');
  const submitBtn = document.getElementById('btnSubmitRegister');

  const toggleReg = document.getElementById('btnToggleRegPwd');
  const toggleConfirm = document.getElementById('btnToggleConfirmPwd');

  if (!form || !nameInput || !emailInput || !pwdInput || !confirmPwdInput || !submitBtn) return;

  const banner = createFeedbackBanner(form, submitBtn);

  // Khôi phục thông tin người dùng đang nhập nếu vừa quay lại từ Điều khoản / Chính sách bảo mật
  const draft = readRegisterDraft();
  if (draft) {
    if (draft.full_name && !nameInput.value) nameInput.value = draft.full_name;
    if (draft.email && !emailInput.value) emailInput.value = draft.email;
    if (bioInput && draft.bio && !bioInput.value) bioInput.value = draft.bio;
    if (termsCheckbox && typeof draft.terms_checked === 'boolean') {
      termsCheckbox.checked = draft.terms_checked;
    }
  }

  const persistDraftNow = () => {
    saveRegisterDraft({
      fullName: nameInput.value,
      email: emailInput.value,
      bio: bioInput ? bioInput.value : '',
      termsChecked: termsCheckbox ? termsCheckbox.checked : true
    });
  };

  // Đảm bảo bấm link Điều khoản / Chính sách bảo mật không xung đột checkbox & giữ nguyên dữ liệu đã nhập
  document.querySelectorAll('.auth-legal-link').forEach((link) => {
    link.addEventListener('click', (e) => {
      e.stopPropagation();
      persistDraftNow();
    });
  });

  if (toggleReg) {
    toggleReg.addEventListener('click', () => {
      pwdInput.type = pwdInput.type === 'password' ? 'text' : 'password';
    });
  }

  if (toggleConfirm) {
    toggleConfirm.addEventListener('click', () => {
      confirmPwdInput.type = confirmPwdInput.type === 'password' ? 'text' : 'password';
    });
  }

  [nameInput, emailInput, pwdInput, confirmPwdInput, bioInput].forEach((input) => {
    if (input) {
      input.addEventListener('input', () => {
        hideBanner(banner);
        if (input === nameInput || input === emailInput || input === bioInput) {
          persistDraftNow();
        }
      });
    }
  });
  if (termsCheckbox) {
    termsCheckbox.addEventListener('change', () => {
      hideBanner(banner);
      persistDraftNow();
    });
  }

  let isSubmitting = false;

  async function handleRegisterSubmit(event) {
    if (event) event.preventDefault();
    if (isSubmitting) return;

    const fullName = nameInput.value.trim();
    const email = emailInput.value.trim();
    const password = pwdInput.value;
    const confirmPassword = confirmPwdInput.value;
    const bio = bioInput ? bioInput.value.trim() : '';

    if (!fullName) {
      showBanner(banner, 'Vui lòng nhập họ và tên của bạn.');
      nameInput.focus();
      return;
    }

    if (!email) {
      showBanner(banner, 'Vui lòng nhập địa chỉ email.');
      emailInput.focus();
      return;
    }

    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      showBanner(banner, 'Địa chỉ email không đúng định dạng (vd: ten@domain.com).');
      emailInput.focus();
      return;
    }

    if (!password) {
      showBanner(banner, 'Vui lòng tạo mật khẩu.');
      pwdInput.focus();
      return;
    }

    if (password.length < 6) {
      showBanner(banner, 'Mật khẩu phải có tối thiểu 6 ký tự.');
      pwdInput.focus();
      return;
    }

    if (password !== confirmPassword) {
      showBanner(banner, 'Mật khẩu nhập lại không khớp. Vui lòng kiểm tra lại.');
      confirmPwdInput.focus();
      return;
    }

    if (termsCheckbox && !termsCheckbox.checked) {
      showBanner(banner, 'Bạn cần đồng ý với Điều khoản sử dụng và Chính sách bảo mật.');
      return;
    }

    hideBanner(banner);
    isSubmitting = true;
    setSubmitLoading(submitBtn, true, 'Đăng ký tài khoản');

    try {
      await authService.register({
        full_name: fullName,
        email,
        password,
        bio
      });
      clearRegisterDraft();
      showBanner(banner, 'Đăng ký thành công! Đang chuyển tới bước chọn gu du lịch...', true);
      window.location.href = 'my_style.html';
    } catch (error) {
      const msg = error?.message || 'Đăng ký tài khoản thất bại. Vui lòng thử lại.';
      showBanner(banner, msg, false);
    } finally {
      isSubmitting = false;
      setSubmitLoading(submitBtn, false, 'Đăng ký tài khoản');
    }
  }

  form.addEventListener('submit', handleRegisterSubmit);
  if (submitBtn.type !== 'submit') {
    submitBtn.addEventListener('click', handleRegisterSubmit);
  }

  ['btnRegisterGoogle', 'btnRegisterApple'].forEach((btnId) => {
    const socialBtn = document.getElementById(btnId);
    socialBtn?.addEventListener('click', () => {
      showToast('Đăng ký nhanh bằng Google/Apple đang được hoàn thiện. Vui lòng điền Email bên trên.', 'info', 3000);
    });
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initRegisterPage);
} else {
  initRegisterPage();
}
