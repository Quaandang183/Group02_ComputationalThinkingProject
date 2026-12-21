"""Configurable SMTP email delivery helper for TripWise authentication flows.

Security guarantees:
- Never logs plaintext OTP codes, recipient credentials, or SMTP passwords.
- Never simulates successful delivery when SMTP is unconfigured or unreachable.
- Uses Python standard library `smtplib` + `ssl` with strict TLS verification.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger(__name__)


class EmailServiceError(RuntimeError):
    """Base error for email delivery failures."""


class EmailNotConfiguredError(EmailServiceError):
    """Raised when required SMTP configuration fields are missing."""


class EmailDeliveryError(EmailServiceError):
    """Raised when SMTP connection, authentication, or send fails."""


def is_email_configured() -> bool:
    """Return True only when minimum required SMTP settings are present."""
    host = str(getattr(settings, "SMTP_HOST", "") or "").strip()
    from_email = str(getattr(settings, "SMTP_FROM_EMAIL", "") or "").strip()
    port = int(getattr(settings, "SMTP_PORT", 0) or 0)
    if not host or not from_email or port <= 0:
        return False
    username = str(getattr(settings, "SMTP_USERNAME", "") or "").strip()
    password = str(getattr(settings, "SMTP_PASSWORD", "") or "")
    # Reject half-configured auth (username set without password or vice versa).
    if bool(username) != bool(password):
        return False
    return True


def _build_otp_message(to_email: str, otp: str, expires_minutes: int) -> EmailMessage:
    from_email = str(settings.SMTP_FROM_EMAIL).strip()
    msg = EmailMessage()
    msg["Subject"] = "TripWise - Mã xác thực đặt lại mật khẩu"
    msg["From"] = f"TripWise <{from_email}>"
    msg["To"] = to_email.strip()

    plain_body = (
        "Xin chào,\n\n"
        "TripWise đã nhận được yêu cầu đặt lại mật khẩu cho tài khoản của bạn.\n"
        f"Mã xác thực OTP gồm 6 chữ số của bạn là: {otp}\n\n"
        f"Mã này có hiệu lực trong {expires_minutes} phút và chỉ sử dụng một lần.\n"
        "Vui lòng KHÔNG chia sẻ mã này cho bất kỳ ai.\n\n"
        "Nếu bạn không thực hiện yêu cầu này, hãy bỏ qua email.\n\n"
        "Trân trọng,\n"
        "Đội ngũ TripWise"
    )
    msg.set_content(plain_body)
    return msg


def send_password_reset_otp_email(to_email: str, otp: str, expires_minutes: int = 5) -> None:
    """Send a 6-digit password reset OTP email over configured SMTP.

    Raises:
        EmailNotConfiguredError: When SMTP is not configured.
        EmailDeliveryError: When sending fails due to network/auth/SMTP errors.
    """
    if not is_email_configured():
        raise EmailNotConfiguredError("SMTP chưa được cấu hình trên máy chủ.")

    host = str(settings.SMTP_HOST).strip()
    port = int(settings.SMTP_PORT)
    username = str(getattr(settings, "SMTP_USERNAME", "") or "").strip()
    password = str(getattr(settings, "SMTP_PASSWORD", "") or "")
    use_tls = bool(getattr(settings, "SMTP_USE_TLS", True))
    timeout = int(getattr(settings, "SMTP_TIMEOUT_SECONDS", 10) or 10)

    msg = _build_otp_message(to_email, otp, expires_minutes)
    ssl_context = ssl.create_default_context()

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl_context) as smtp:
                if username and password:
                    smtp.login(username, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as smtp:
                smtp.ehlo()
                if use_tls:
                    smtp.starttls(context=ssl_context)
                    smtp.ehlo()
                if username and password:
                    smtp.login(username, password)
                smtp.send_message(msg)
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        # Log ONLY the error class name — never recipient, OTP, or credentials.
        logger.warning("Password reset email delivery failed (%s)", type(exc).__name__)
        raise EmailDeliveryError("Không thể gửi email xác thực lúc này.") from exc
