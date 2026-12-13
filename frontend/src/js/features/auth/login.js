/**
 * // Đường dẫn: frontend/src/js/features/auth/login.js
 * TripWise - Login Screen Controller (src/screens/auth/login.html)
 */

import { authService } from '../../services/auth.service.js';
import {
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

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

function setSubmitLoading(btn, isLoading, defaultLabel = 'Đăng nhập') {
  setButtonLoading(btn, isLoading, isLoading ? 'Đang đăng nhập...' : defaultLabel);
}

function initLoginPage() {
  initGlobalNetworkAndKeyboardGuard();
  const form = document.getElementById('loginForm');
  const identityInput = document.getElementById('login-identity');
  const pwdInput = document.getElementById('login-pwd');
  const toggleBtn = document.getElementById('btnToggleLoginPwd');
  const forgotBtn = document.getElementById('btnForgotPassword');
  const submitBtn = document.getElementById('btnSubmitLogin');

  if (!form || !identityInput || !pwdInput || !submitBtn) return;

  forgotBtn?.addEventListener('click', () => {
    const emailVal = identityInput.value.trim();
    showToast(
      emailVal
        ? `Hướng dẫn đặt lại mật khẩu sẽ được gửi tới "${emailVal}" nếu tài khoản tồn tại.`
        : 'Vui lòng nhập email của bạn để nhận hướng dẫn đặt lại mật khẩu.',
      'info',
      3400
    );
  });

  const banner = createFeedbackBanner(form, submitBtn);

  // Hiển thị thông báo nếu vừa bị điều hướng từ lỗi 401
  try {
    const authNotice = sessionStorage.getItem('tripwise_auth_notice');
    if (authNotice) {
      showBanner(banner, authNotice, false);
      sessionStorage.removeItem('tripwise_auth_notice');
    }
  } catch {
    // Ignore storage access errors
  }

  // Eye toggle ẩn/hiện mật khẩu
  if (toggleBtn) {
    toggleBtn.addEventListener('click', () => {
      pwdInput.type = pwdInput.type === 'password' ? 'text' : 'password';
    });
  }

  // Ẩn thông báo lỗi khi người dùng gõ lại
  [identityInput, pwdInput].forEach((input) => {
    input.addEventListener('input', () => hideBanner(banner));
  });

  let isSubmitting = false;

  async function handleLoginSubmit(event) {
    if (event) event.preventDefault();
    if (isSubmitting) return;

    const identity = identityInput.value.trim();
    const password = pwdInput.value;

    if (!identity) {
      showBanner(banner, 'Vui lòng nhập email hoặc tên đăng nhập.');
      identityInput.focus();
      return;
    }

    if (identity.includes('@') && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(identity)) {
      showBanner(banner, 'Định dạng email chưa hợp lệ. Vui lòng kiểm tra lại.');
      identityInput.focus();
      return;
    }

    if (!password) {
      showBanner(banner, 'Vui lòng nhập mật khẩu.');
      pwdInput.focus();
      return;
    }

    if (password.length < 6) {
      showBanner(banner, 'Mật khẩu phải có ít nhất 6 ký tự.');
      pwdInput.focus();
      return;
    }

    hideBanner(banner);
    isSubmitting = true;
    setSubmitLoading(submitBtn, true, 'Đăng nhập');

    try {
      await authService.login(identity, password);
      showBanner(banner, 'Đăng nhập thành công! Đang chuyển tới Trang chủ...', true);
      window.location.href = '../trip/home.html';
    } catch (error) {
      const msg = error?.message || 'Đăng nhập thất bại. Vui lòng thử lại.';
      showBanner(banner, msg, false);
    } finally {
      isSubmitting = false;
      setSubmitLoading(submitBtn, false, 'Đăng nhập');
    }
  }

  form.addEventListener('submit', handleLoginSubmit);
  if (submitBtn.type !== 'submit') {
    submitBtn.addEventListener('click', handleLoginSubmit);
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initLoginPage);
} else {
  initLoginPage();
}
