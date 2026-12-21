/**
 * // Đường dẫn: frontend/src/js/features/auth/reset-password.js
 * TripWise - Reset Password Multi-Step Flow Controller (src/screens/auth/reset_password.html)
 */

import { authService } from '../../services/auth.service.js';
import { isAuthenticated, clearAuthSession } from '../../core/auth-storage.js';
import { setButtonLoading, initGlobalNetworkAndKeyboardGuard } from '../../components/ui-state.js';

const STEP_META = {
  request: {
    pill: 'Khôi phục tài khoản',
    title: 'Quên mật khẩu?',
    subtitle: 'Nhập email hoặc số điện thoại đã đăng ký để nhận mã xác thực khôi phục mật khẩu.'
  },
  otp: {
    pill: 'Bước 1 / 2',
    title: 'Nhập mã xác thực',
    subtitle: 'Mã OTP gồm 6 chữ số đã được gửi tới tài khoản của bạn.'
  },
  'new-pwd': {
    pill: 'Bước 2 / 2',
    title: 'Tạo mật khẩu mới',
    subtitle: 'Mật khẩu mới cần khác với mật khẩu trước đây để đảm bảo an toàn.'
  },
  success: {
    pill: 'Hoàn tất',
    title: 'Khôi phục thành công',
    subtitle: 'Tài khoản của bạn đã sẵn sàng đăng nhập bằng mật khẩu mới.'
  }
};

function setBanner(bannerEl, message, isSuccess = false) {
  if (!bannerEl) return;
  if (!message) {
    bannerEl.style.display = 'none';
    bannerEl.textContent = '';
    bannerEl.classList.remove('is-success');
    return;
  }
  bannerEl.textContent = message;
  bannerEl.style.display = 'block';
  bannerEl.classList.toggle('is-success', Boolean(isSuccess));
}

function initResetPasswordPage() {
  initGlobalNetworkAndKeyboardGuard();

  const btnBack = document.getElementById('btnResetBack');
  const stepPillEl = document.getElementById('resetStepPill');
  const heroTitleEl = document.getElementById('resetHeroHeading');
  const heroSubtitleEl = document.getElementById('resetHeroSubtitle');

  const panels = {
    request: document.getElementById('resetStepRequest'),
    otp: document.getElementById('resetStepOtp'),
    'new-pwd': document.getElementById('resetStepNewPwd'),
    success: document.getElementById('resetStepSuccess')
  };

  // Step 1 controls
  const requestForm = document.getElementById('resetRequestForm');
  const btnMethodEmail = document.getElementById('btnMethodEmail');
  const btnMethodPhone = document.getElementById('btnMethodPhone');
  const contactLabel = document.getElementById('resetContactLabel');
  const contactInput = document.getElementById('resetContactInput');
  const requestBanner = document.getElementById('resetRequestBanner');
  const btnSendOtp = document.getElementById('btnSendResetOtp');

  // Step 2 controls
  const otpForm = document.getElementById('resetOtpForm');
  const otpInputs = Array.from(document.querySelectorAll('#resetOtpForm .reset-otp-box'));
  const otpDemoHint = document.getElementById('resetOtpDemoHint');
  const btnResendOtp = document.getElementById('btnResendOtp');
  const otpBanner = document.getElementById('resetOtpBanner');
  const btnVerifyOtp = document.getElementById('btnVerifyOtp');
  const btnChangeMethod = document.getElementById('btnChangeResetMethod');

  // Step 3 controls
  const newPwdForm = document.getElementById('resetNewPwdForm');
  const newPwdInput = document.getElementById('resetNewPwdInput');
  const confirmPwdInput = document.getElementById('resetConfirmPwdInput');
  const btnToggleNewPwd = document.getElementById('btnToggleNewPwd');
  const btnToggleConfirmPwd = document.getElementById('btnToggleConfirmPwd');
  const ruleLength = document.getElementById('ruleLength');
  const ruleUpperNum = document.getElementById('ruleUpperNum');
  const ruleSpecial = document.getElementById('ruleSpecial');
  const newPwdBanner = document.getElementById('resetNewPwdBanner');
  const btnUpdatePwd = document.getElementById('btnUpdatePassword');

  // Step 4 controls
  const btnGoLogin = document.getElementById('btnGoLoginAfterReset');
  const linkHome = document.getElementById('linkResetHome');

  if (!requestForm || !otpForm || !newPwdForm) return;

  let currentStep = 'request';
  let currentMethod = 'email';
  let targetContact = '';
  let verifiedOtp = '';
  let resetToken = '';
  let countdownTimer = null;
  let remainingSeconds = 60;

  function showStep(stepKey) {
    currentStep = stepKey;
    Object.entries(panels).forEach(([key, panel]) => {
      if (panel) panel.hidden = key !== stepKey;
    });

    const meta = STEP_META[stepKey] || STEP_META.request;
    if (stepPillEl) stepPillEl.textContent = meta.pill;
    if (heroTitleEl) heroTitleEl.textContent = meta.title;
    if (heroSubtitleEl) {
      if (stepKey === 'otp' && targetContact) {
        heroSubtitleEl.textContent = `Mã OTP gồm 6 chữ số đã được gửi tới ${targetContact}`;
      } else {
        heroSubtitleEl.textContent = meta.subtitle;
      }
    }
  }

  function applyMethod(method) {
    currentMethod = method === 'phone' ? 'phone' : 'email';
    const isPhone = currentMethod === 'phone';
    btnMethodEmail?.classList.toggle('active', !isPhone);
    btnMethodEmail?.setAttribute('aria-selected', isPhone ? 'false' : 'true');
    btnMethodPhone?.classList.toggle('active', isPhone);
    btnMethodPhone?.setAttribute('aria-selected', isPhone ? 'true' : 'false');

    if (contactLabel) {
      contactLabel.textContent = isPhone ? 'Số điện thoại' : 'Địa chỉ Email';
    }
    if (contactInput) {
      contactInput.type = isPhone ? 'tel' : 'email';
      contactInput.placeholder = isPhone ? '0912 345 678' : 'linh.nguyen@gmail.com';
    }
    setBanner(requestBanner, '');
  }

  function stopCountdown() {
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }

  function startCountdown(seconds = 45) {
    stopCountdown();
    remainingSeconds = Math.max(0, Number(seconds) || 45);
    const renderTimer = () => {
      if (!btnResendOtp) return;
      if (remainingSeconds <= 0) {
        btnResendOtp.disabled = false;
        btnResendOtp.textContent = 'Gửi lại mã';
        stopCountdown();
        return;
      }
      btnResendOtp.disabled = true;
      const secsStr = String(remainingSeconds).padStart(2, '0');
      btnResendOtp.textContent = `Gửi lại sau 00:${secsStr}`;
    };

    renderTimer();
    countdownTimer = setInterval(() => {
      remainingSeconds -= 1;
      renderTimer();
    }, 1000);
  }

  function getOtpValue() {
    return otpInputs.map((input) => input.value.trim()).join('');
  }

  function syncOtpBoxStates() {
    otpInputs.forEach((input) => {
      input.classList.toggle('is-filled', Boolean(input.value.trim()));
    });
  }

  function updatePasswordRuleUI(pwd) {
    const hasLength = pwd.length >= 8;
    const hasUpperNum = /[A-Z]/.test(pwd) && /[0-9]/.test(pwd);
    const hasSpecial = /[^A-Za-z0-9]/.test(pwd);

    const setRuleState = (el, valid) => {
      if (!el) return;
      el.classList.toggle('is-valid', valid);
      const iconEl = el.querySelector('.reset-rule-icon');
      if (iconEl) iconEl.textContent = valid ? '✓' : '○';
    };

    setRuleState(ruleLength, hasLength);
    setRuleState(ruleUpperNum, hasUpperNum);
    setRuleState(ruleSpecial, hasSpecial);
    return { hasLength, hasUpperNum, hasSpecial };
  }

  // Prefill email if navigated from login.html?email=...
  try {
    const params = new URLSearchParams(window.location.search);
    const prefill = (params.get('email') || '').trim();
    if (prefill && contactInput) {
      if (/^(?:\+?84|0)\d{8,10}$/.test(prefill.replace(/[\s.-]/g, ''))) {
        applyMethod('phone');
      } else {
        applyMethod('email');
      }
      contactInput.value = prefill;
    }
  } catch {
    // Ignore malformed query string
  }

  btnBack?.addEventListener('click', () => {
    if (currentStep === 'otp') {
      stopCountdown();
      showStep('request');
    } else if (currentStep === 'new-pwd') {
      showStep('otp');
    } else {
      window.location.href = 'login.html';
    }
  });

  btnMethodEmail?.addEventListener('click', () => applyMethod('email'));
  btnMethodPhone?.addEventListener('click', () => applyMethod('phone'));
  contactInput?.addEventListener('input', () => setBanner(requestBanner, ''));

  requestForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    setBanner(requestBanner, '');
    const contact = contactInput?.value?.trim() || '';
    if (!contact) {
      setBanner(requestBanner, currentMethod === 'phone' ? 'Vui lòng nhập số điện thoại.' : 'Vui lòng nhập địa chỉ email.');
      contactInput?.focus();
      return;
    }

    setButtonLoading(btnSendOtp, true, 'Đang gửi mã...');
    try {
      const res = await authService.requestPasswordReset({ method: currentMethod, contact });
      targetContact = res?.contact || contact;
      otpInputs.forEach((box) => {
        box.value = '';
      });
      syncOtpBoxStates();
      setBanner(otpBanner, '');

      if (otpDemoHint) {
        if (res?.demo_otp) {
          otpDemoHint.hidden = false;
          otpDemoHint.textContent = `Mã xác thực thử nghiệm: ${res.demo_otp}`;
        } else {
          otpDemoHint.hidden = true;
          otpDemoHint.textContent = '';
        }
      }

      showStep('otp');
      startCountdown(res?.resend_after ?? res?.expires_in ?? 60);
      otpInputs[0]?.focus();
    } catch (err) {
      setBanner(requestBanner, err?.message || 'Không thể gửi mã xác thực. Vui lòng thử lại.');
    } finally {
      setButtonLoading(btnSendOtp, false, 'Gửi mã xác nhận');
    }
  });

  otpInputs.forEach((input, idx) => {
    input.addEventListener('input', (e) => {
      const digits = String(e.target.value || '').replace(/\D/g, '');
      if (digits.length > 1) {
        digits.split('').slice(0, otpInputs.length - idx).forEach((ch, offset) => {
          otpInputs[idx + offset].value = ch;
        });
        const nextFocus = Math.min(idx + digits.length, otpInputs.length - 1);
        otpInputs[nextFocus]?.focus();
      } else {
        input.value = digits;
        if (digits && idx < otpInputs.length - 1) {
          otpInputs[idx + 1]?.focus();
        }
      }
      syncOtpBoxStates();
      setBanner(otpBanner, '');
    });

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Backspace' && !input.value && idx > 0) {
        otpInputs[idx - 1].value = '';
        otpInputs[idx - 1].focus();
        syncOtpBoxStates();
      }
    });

    input.addEventListener('paste', (e) => {
      const pasted = (e.clipboardData?.getData('text') || '').replace(/\D/g, '').slice(0, 6);
      if (!pasted) return;
      e.preventDefault();
      otpInputs.forEach((box, i) => {
        box.value = pasted[i] || '';
      });
      syncOtpBoxStates();
      otpInputs[Math.min(pasted.length, 5)]?.focus();
    });
  });

  btnResendOtp?.addEventListener('click', async () => {
    if (btnResendOtp.disabled || !targetContact) return;
    setBanner(otpBanner, '');
    try {
      const res = await authService.requestPasswordReset({ method: currentMethod, contact: targetContact });
      if (otpDemoHint && res?.demo_otp) {
        otpDemoHint.hidden = false;
        otpDemoHint.textContent = `Mã xác thực thử nghiệm mới: ${res.demo_otp}`;
      }
      startCountdown(res?.resend_after ?? res?.expires_in ?? 60);
      setBanner(otpBanner, 'Đã gửi lại mã xác thực mới.', true);
    } catch (err) {
      setBanner(otpBanner, err?.message || 'Không thể gửi lại mã.');
    }
  });

  btnChangeMethod?.addEventListener('click', () => {
    stopCountdown();
    showStep('request');
    contactInput?.focus();
  });

  otpForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    setBanner(otpBanner, '');
    const code = getOtpValue();
    if (code.length < 6) {
      setBanner(otpBanner, 'Vui lòng nhập đầy đủ 6 chữ số OTP.');
      otpInputs[Math.min(code.length, 5)]?.focus();
      return;
    }

    setButtonLoading(btnVerifyOtp, true, 'Đang xác nhận...');
    try {
      const verifyRes = await authService.verifyPasswordResetOtp({ contact: targetContact, otp: code });
      verifiedOtp = code;
      resetToken = String(verifyRes?.reset_token || '');
      stopCountdown();
      newPwdInput.value = '';
      confirmPwdInput.value = '';
      updatePasswordRuleUI('');
      setBanner(newPwdBanner, '');
      showStep('new-pwd');
      newPwdInput?.focus();
    } catch (err) {
      setBanner(otpBanner, err?.message || 'Mã xác thực không hợp lệ.');
    } finally {
      setButtonLoading(btnVerifyOtp, false, 'Xác nhận');
    }
  });

  btnToggleNewPwd?.addEventListener('click', () => {
    if (!newPwdInput) return;
    newPwdInput.type = newPwdInput.type === 'password' ? 'text' : 'password';
  });

  btnToggleConfirmPwd?.addEventListener('click', () => {
    if (!confirmPwdInput) return;
    confirmPwdInput.type = confirmPwdInput.type === 'password' ? 'text' : 'password';
  });

  newPwdInput?.addEventListener('input', () => {
    updatePasswordRuleUI(newPwdInput.value);
    setBanner(newPwdBanner, '');
  });
  confirmPwdInput?.addEventListener('input', () => setBanner(newPwdBanner, ''));

  newPwdForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    setBanner(newPwdBanner, '');
    const pwd = newPwdInput?.value || '';
    const confirmPwd = confirmPwdInput?.value || '';
    const rules = updatePasswordRuleUI(pwd);

    if (!rules.hasLength || !rules.hasUpperNum) {
      setBanner(newPwdBanner, 'Mật khẩu mới cần ít nhất 8 ký tự, bao gồm chữ hoa và chữ số.');
      newPwdInput?.focus();
      return;
    }

    if (pwd !== confirmPwd) {
      setBanner(newPwdBanner, 'Mật khẩu xác nhận không khớp. Vui lòng kiểm tra lại.');
      confirmPwdInput?.focus();
      return;
    }

    setButtonLoading(btnUpdatePwd, true, 'Đang cập nhật...');
    try {
      await authService.confirmPasswordReset({
        contact: targetContact,
        otp: verifiedOtp,
        reset_token: resetToken,
        new_password: pwd,
        confirm_password: confirmPwd
      });
      resetToken = '';
      verifiedOtp = '';
      // Clear any stale local session since server revoked all previous tokens.
      clearAuthSession();

      if (btnGoLogin) {
        btnGoLogin.href = targetContact
          ? `login.html?email=${encodeURIComponent(targetContact)}`
          : 'login.html';
      }
      if (linkHome) {
        linkHome.href = isAuthenticated() ? '../trip/home.html' : 'intro.html';
      }
      showStep('success');
    } catch (err) {
      setBanner(newPwdBanner, err?.message || 'Không thể cập nhật mật khẩu. Vui lòng thử lại.');
    } finally {
      setButtonLoading(btnUpdatePwd, false, 'Cập nhật mật khẩu');
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initResetPasswordPage);
} else {
  initResetPasswordPage();
}
