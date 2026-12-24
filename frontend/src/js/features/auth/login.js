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

  try {
    const params = new URLSearchParams(window.location.search);
    const prefillEmail = (params.get('email') || '').trim();
    if (prefillEmail && !identityInput.value.trim()) {
      identityInput.value = prefillEmail;
    }
  } catch {
    // Ignore malformed query string
  }

  forgotBtn?.addEventListener('click', () => {
    const identityVal = identityInput.value.trim();
    const targetUrl = identityVal
      ? `reset_password.html?email=${encodeURIComponent(identityVal)}`
      : 'reset_password.html';
    window.location.href = targetUrl;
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

  const btnGoogle = document.getElementById('btnLoginGoogle');
  const btnApple = document.getElementById('btnLoginApple');

  async function triggerGoogleSignIn() {
    if (isSubmitting) return;
    hideBanner(banner);
    isSubmitting = true;
    if (btnGoogle) setButtonLoading(btnGoogle, true, 'Đang kết nối Google...');
    try {
      await authService.startGoogleSignIn({ redirectPath: window.location.pathname });
    } catch (error) {
      const msg = error?.message || 'Không thể khởi tạo đăng nhập Google lúc này.';
      showBanner(banner, msg, false);
      showToast(msg, 'info', 3500);
      isSubmitting = false;
      if (btnGoogle) setButtonLoading(btnGoogle, false, 'Google');
    }
  }

  function handleIncomingGoogleCallbackParams(callbackParams) {
    if (!(callbackParams instanceof URLSearchParams)) return false;
    if (!callbackParams.has('code') && !callbackParams.has('error') && !callbackParams.has('error_code')) {
      return false;
    }
    hideBanner(banner);
    if (btnGoogle) setButtonLoading(btnGoogle, true, 'Đang xác thực Google...');
    authService
      .completeGoogleCallback(callbackParams)
      .then((session) => {
        if (session) {
          showBanner(banner, 'Đăng nhập Google thành công! Đang chuyển tới Trang chủ...', true);
          window.location.href = '../trip/home.html';
        }
      })
      .catch((err) => {
        showBanner(banner, err?.message || 'Đăng nhập bằng Google thất bại. Vui lòng thử lại.', false);
      })
      .finally(() => {
        isSubmitting = false;
        if (btnGoogle) setButtonLoading(btnGoogle, false, 'Google');
      });
    return true;
  }

  // Lắng nghe callback OAuth deep link khi màn hình login đang mở sẵn trên Android (warm start)
  window.addEventListener('tripwise:oauth-callback-params', (event) => {
    try {
      const rawQuery = String(event?.detail?.query || '');
      if (rawQuery) {
        handleIncomingGoogleCallbackParams(new URLSearchParams(rawQuery));
      }
    } catch {
      // Ignore malformed deep-link event detail
    }
  });

  // Xử lý callback OAuth Google (?code=... hoặc ?error=...) hoặc khởi chạy từ màn hình Intro (?google=1)
  try {
    const callbackParams = new URLSearchParams(window.location.search);
    if (callbackParams.has('code') || callbackParams.has('error') || callbackParams.has('error_code')) {
      const cleanUrl = `${window.location.pathname}`;
      window.history.replaceState({}, document.title, cleanUrl);
      handleIncomingGoogleCallbackParams(callbackParams);
    } else if (callbackParams.get('google') === '1') {
      const cleanUrl = `${window.location.pathname}`;
      window.history.replaceState({}, document.title, cleanUrl);
      void triggerGoogleSignIn();
    }
  } catch {
    // Ignore malformed callback query string
  }

  btnGoogle?.addEventListener('click', () => {
    void triggerGoogleSignIn();
  });

  btnApple?.addEventListener('click', () => {
    showToast('Đăng nhập bằng Apple hiện chưa được hỗ trợ. Vui lòng dùng Google hoặc Email & Mật khẩu.', 'info', 3000);
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initLoginPage);
} else {
  initLoginPage();
}
