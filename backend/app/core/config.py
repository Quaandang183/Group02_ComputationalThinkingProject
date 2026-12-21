"""
TRIPWISE - Core System Configuration (config.py)
Tự động nạp và kiểm tra tính hợp lệ của các biến môi trường từ .env.
Đảm bảo an toàn, không bao giờ để lộ API Key nhạy cảm.
"""

from collections.abc import Iterable
import logging
from pathlib import Path
import re
import traceback
from typing import Dict, List
from urllib.parse import quote, quote_plus, unquote
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BACKEND_DIR / ".env"

DEFAULT_DEV_JWT_SECRET = "default_insecure_secret_key_change_in_production"
DEFAULT_DEV_DATABASE_URL = "sqlite:///./tripwise_dalat.db"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
REDACTED_VALUE = "***REDACTED***"

SENSITIVE_SETTING_FIELDS = frozenset({
    "DATABASE_URL",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_ANON_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_MAPS_API_KEY",
    "TOMTOM_API_KEY",
    "OPENWEATHER_API_KEY",
    "JWT_SECRET_KEY",
    "SMTP_PASSWORD",
    "PASSWORD_RESET_SECRET",
})

_SENSITIVE_KEY_NAMES = (
    r"(?:x-goog-api-key|x-api-key|proxy-authorization|authorization|apikey|"
    r"api[_-]?key|jwt[_-]?secret[_-]?key|service[_-]?role[_-]?key|"
    r"supabase[_-]?(?:service[_-]?role[_-]?key|anon[_-]?key|key)|"
    r"(?:gemini|google[_-]?maps|tomtom|openweather)[_-]?api[_-]?key|"
    r"smtp[_-]?password|password[_-]?reset[_-]?secret|reset[_-]?token|"
    r"access[_-]?token|refresh[_-]?token|client[_-]?secret)"
)
_AUTH_SCHEME = r"(?:(?:Bearer|Basic|Token|ApiKey)\s+)?"

_URI_CREDENTIALS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/\s@\"'<>]+:)([^@\s/\"'<>]+)(@)"
)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api_key|apikey|appid|token|access_token|refresh_token|secret)=)"
    r"([^&\s\"'<>)\],;]+)",
    re.IGNORECASE,
)
_ENCODED_QUERY_SECRET_RE = re.compile(
    r"((?:%3F|%26|[?&])(?:key|api_key|apikey|appid|token|access_token|refresh_token|secret)%3D)"
    r"((?:(?!%26)[^&\s\"'<>)\],;])+)",
    re.IGNORECASE,
)
# Matches dict-style ({'x-goog-api-key': '...'}), tuple-style (('x-goog-api-key', '...')),
# and bytes-style HTTP debug headers ([(b'x-goog-api-key', b'...')]).
_STRUCTURED_SECRET_RE = re.compile(
    rf"((?:b)?(?P<kq>['\"]){_SENSITIVE_KEY_NAMES}(?P=kq)(?:\s*:\s*|\s*,\s*)(?:b)?(?P<vq>['\"]){_AUTH_SCHEME})"
    rf"((?:(?!(?P=vq)).)+)(?P=vq)",
    re.IGNORECASE,
)
_PLAIN_HEADER_SECRET_RE = re.compile(
    rf"(\b{_SENSITIVE_KEY_NAMES}\s*[:=]\s*{_AUTH_SCHEME})([^\s,;\"'<>)\]\}}]+)",
    re.IGNORECASE,
)
_ENCODED_HEADER_SECRET_RE = re.compile(
    r"((?:authorization|x-goog-api-key|x-api-key|apikey)%3A(?:%20|\+)*"
    r"(?:(?:Bearer|Basic|Token|ApiKey)(?:%20|\+)+)?)((?:(?!%26)[^&\s\"'<>)\],;])+)",
    re.IGNORECASE,
)
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")
_SUPABASE_KEY_RE = re.compile(r"\b(?:sb_secret|sb_publishable|sbp)_[0-9A-Za-z_-]{12,}\b")
_JWT_TOKEN_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{4,}\.eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b"
)


def _expand_secret_variants(secret: str) -> tuple[str, ...]:
    trimmed = secret.strip()
    if len(trimmed) < 6:
        return ()
    variants: list[str] = [trimmed]
    for candidate in (quote(trimmed, safe=""), quote_plus(trimmed), unquote(trimmed)):
        if len(candidate) >= 6 and candidate not in variants:
            variants.append(candidate)
    return tuple(variants)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Redact credentials, structured/bytes headers, query params, JWTs, and runtime secrets."""
    if not text:
        return text
    sanitized = _URI_CREDENTIALS_RE.sub(rf"\1{REDACTED_VALUE}\3", text)
    sanitized = _QUERY_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _ENCODED_QUERY_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _STRUCTURED_SECRET_RE.sub(rf"\1{REDACTED_VALUE}\g<vq>", sanitized)
    sanitized = _PLAIN_HEADER_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _ENCODED_HEADER_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _GOOGLE_API_KEY_RE.sub(REDACTED_VALUE, sanitized)
    sanitized = _SUPABASE_KEY_RE.sub(REDACTED_VALUE, sanitized)
    sanitized = _JWT_TOKEN_RE.sub(REDACTED_VALUE, sanitized)
    for secret in extra_secrets:
        if isinstance(secret, str):
            for variant in _expand_secret_variants(secret):
                if variant in sanitized:
                    sanitized = sanitized.replace(variant, REDACTED_VALUE)
    return sanitized


class Settings(BaseSettings):
    # App General Settings
    APP_NAME: str = "TripWise Da Lat Backend"
    APP_ENV: str = "development"
    DEBUG: bool = True

    # Database Configuration
    DATABASE_URL: str = Field(
        default=DEFAULT_DEV_DATABASE_URL,
        description="Chuỗi kết nối CSDL (PostgreSQL hoặc SQLite)"
    )

    # Supabase Credentials
    SUPABASE_URL: str = Field(default="", description="Supabase Project URL")
    SUPABASE_SERVICE_ROLE_KEY: str = Field(default="", description="Secret Key admin cho backend")
    SUPABASE_ANON_KEY: str = Field(default="", description="Publishable Key cho client")

    # AI & External Tool Services
    GEMINI_API_KEY: str = Field(default="", description="Google Gemini AI Vision & Planning API Key")
    GEMINI_MODEL: str = Field(
        default=DEFAULT_GEMINI_MODEL,
        description="Tên mô hình Google Gemini sử dụng cho AI Planning & Memory"
    )
    GOOGLE_MAPS_API_KEY: str = Field(default="", description="Google Maps Platform API Key")
    TOMTOM_API_KEY: str = Field(default="", description="TomTom Routing & Traffic API Key")
    OPENWEATHER_API_KEY: str = Field(default="", description="OpenWeatherMap API Key")

    # Security & Auth Settings (JWT)
    JWT_SECRET_KEY: str = Field(
        default=DEFAULT_DEV_JWT_SECRET,
        description="Khóa bí mật dùng để ký và xác thực JWT Token"
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(
        default=1440,
        ge=5,
        le=10080,
        description="Thời hạn JWT Access Token (tối thiểu 5 phút, tối đa 7 ngày)"
    )

    # Rate Limiting & Networking
    DEFAULT_RATE_LIMIT: str = "60/minute"
    AI_RATE_LIMIT: str = "3/minute"

    # Mobile Deep Linking & CORS
    MOBILE_DEEP_LINK_SCHEME: str = "tripwise://"
    ALLOWED_ORIGINS: str = "http://localhost:3000,http://localhost:8081,tripwise://*"

    # Optional Google OAuth / OIDC Sign-In settings (BUG-08)
    GOOGLE_CLIENT_ID: str = Field(
        default="",
        description="Google OAuth 2.0 Web/Mobile Client ID (public identifier for OIDC audience validation)",
    )
    GOOGLE_OAUTH_ENABLED: bool = Field(
        default=False,
        description="Bật khi Google provider đã được kích hoạt trên Supabase Auth hoặc Google Cloud OAuth",
    )
    PLANNING_FALLBACK_ENABLED: bool = Field(
        default=True,
        description="Bật cơ chế tự sửa cục bộ + lập lịch từ danh mục xác minh + template khi Gemini gặp lỗi",
    )

    # Optional SMTP & Password Recovery Settings (BUG-03)
    SMTP_HOST: str = Field(default="", description="Máy chủ SMTP gửi email OTP khôi phục mật khẩu")
    SMTP_PORT: int = Field(default=587, ge=1, le=65535, description="Cổng máy chủ SMTP (thường là 587 STARTTLS hoặc 465 SSL)")
    SMTP_USERNAME: str = Field(default="", description="Tên đăng nhập SMTP")
    SMTP_PASSWORD: str = Field(default="", description="Mật khẩu hoặc App Password SMTP")
    SMTP_FROM_EMAIL: str = Field(default="", description="Địa chỉ email người gửi (From)")
    SMTP_USE_TLS: bool = Field(default=True, description="Bật STARTTLS khi kết nối SMTP cổng 587")
    SMTP_TIMEOUT_SECONDS: int = Field(default=10, ge=2, le=30, description="Thời gian chờ kết nối SMTP (giây)")

    PASSWORD_RESET_SECRET: str = Field(
        default="",
        description="Khóa bí mật HMAC riêng cho băm OTP/reset token (để trống sẽ dẫn xuất từ JWT_SECRET_KEY)",
    )
    PASSWORD_RESET_OTP_TTL_SECONDS: int = Field(default=300, ge=60, le=900, description="Thời hạn OTP (giây, mặc định 5 phút)")
    PASSWORD_RESET_RESEND_COOLDOWN_SECONDS: int = Field(default=60, ge=10, le=300, description="Thời gian chờ gửi lại OTP (giây)")
    PASSWORD_RESET_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=10, description="Số lần nhập sai OTP tối đa")
    PASSWORD_RESET_TOKEN_TTL_SECONDS: int = Field(default=600, ge=60, le=1800, description="Thời hạn mã đặt lại mật khẩu dùng một lần (giây)")
    PASSWORD_RESET_IP_LIMIT: str = Field(default="10/10minute", description="Giới hạn yêu cầu khôi phục mật khẩu theo IP")

    @property
    def cors_origins(self) -> List[str]:
        return [origin.strip() for origin in self.ALLOWED_ORIGINS.split(",") if origin.strip()]

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Chặn cấu hình không an toàn (secret mặc định, CORS wildcard, SQLite) khi chạy production."""
        self.GEMINI_MODEL = self.GEMINI_MODEL.strip()
        if not self.GEMINI_MODEL:
            raise ValueError("GEMINI_MODEL không được để trống.")

        db_url = (self.DATABASE_URL or "").strip()
        if not db_url:
            raise ValueError("DATABASE_URL không được để trống.")

        if self.APP_ENV.strip().lower() == "production":
            if not db_url.lower().startswith(("postgresql://", "postgresql+", "postgres://")):
                raise ValueError(
                    "Môi trường production yêu cầu DATABASE_URL sử dụng PostgreSQL, không được fallback sang SQLite."
                )
            if self.JWT_SECRET_KEY == DEFAULT_DEV_JWT_SECRET or len(self.JWT_SECRET_KEY) < 32:
                raise ValueError(
                    "JWT_SECRET_KEY trong môi trường production phải được cấu hình riêng và dài tối thiểu 32 ký tự."
                )
            if "*" in self.cors_origins:
                raise ValueError(
                    "Không được phép dùng wildcard '*' trong ALLOWED_ORIGINS ở môi trường production."
                )
            if self.DEBUG:
                raise ValueError("Không được bật DEBUG=True trong môi trường production.")
        return self

    def _database_backend(self) -> str:
        url = (self.DATABASE_URL or "").strip().lower()
        if url.startswith("sqlite"):
            return "sqlite"
        if url.startswith(("postgresql://", "postgresql+", "postgres://")):
            return "postgresql"
        return "other"

    def masked_summary(self) -> Dict[str, object]:
        """Trả về tóm tắt cấu hình đã ẩn toàn bộ khóa nhạy cảm để phục vụ kiểm tra/log an toàn."""
        return {
            "app_name": self.APP_NAME,
            "app_env": self.APP_ENV,
            "debug": self.DEBUG,
            "database_backend": self._database_backend(),
            "gemini_model": self.GEMINI_MODEL,
            "jwt_algorithm": self.JWT_ALGORITHM,
            "access_token_expire_minutes": self.ACCESS_TOKEN_EXPIRE_MINUTES,
            "default_rate_limit": self.DEFAULT_RATE_LIMIT,
            "ai_rate_limit": self.AI_RATE_LIMIT,
            "has_supabase_url": bool(self.SUPABASE_URL.strip()),
            "has_supabase_anon_key": bool(self.SUPABASE_ANON_KEY.strip()),
            "has_supabase_service_role_key": bool(self.SUPABASE_SERVICE_ROLE_KEY.strip()),
            "has_gemini_key": bool(self.GEMINI_API_KEY.strip()),
            "has_maps_key": bool(self.GOOGLE_MAPS_API_KEY.strip() or self.TOMTOM_API_KEY.strip()),
            "has_google_maps_key": bool(self.GOOGLE_MAPS_API_KEY.strip()),
            "has_tomtom_key": bool(self.TOMTOM_API_KEY.strip()),
            "has_weather_key": bool(self.OPENWEATHER_API_KEY.strip()),
            "has_smtp_configured": bool(self.SMTP_HOST.strip() and self.SMTP_FROM_EMAIL.strip()),
            "using_default_jwt_secret": self.JWT_SECRET_KEY == DEFAULT_DEV_JWT_SECRET,
        }

    def __repr_args__(self):
        """Redact sensitive credentials from repr() and str() to prevent traceback/log leakage."""
        for key, value in super().__repr_args__():
            if key == "DATABASE_URL":
                masked = f"{self._database_backend()}://{REDACTED_VALUE}" if str(value or "").strip() else ""
                yield key, masked
            elif key in SENSITIVE_SETTING_FIELDS:
                yield key, (REDACTED_VALUE if str(value or "").strip() else "")
            else:
                yield key, value

    # Note: In Pydantic v2, hide_input_in_errors=True suppresses input_value in formatted
    # str(ValidationError) tracebacks, but ValidationError.errors() / .json() still include
    # raw "input" unless callers explicitly pass include_input=False (and model_dump() is
    # unredacted). Use masked_summary() for safe diagnostic serialization.
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )


settings = Settings()


def _active_secret_values() -> tuple[str, ...]:
    values: list[str] = []
    for field_name in SENSITIVE_SETTING_FIELDS:
        raw = str(getattr(settings, field_name, "") or "").strip()
        if not raw:
            continue
        if field_name == "DATABASE_URL":
            match = _URI_CREDENTIALS_RE.search(raw)
            if match and len(match.group(2)) >= 6:
                values.append(match.group(2))
            continue
        if len(raw) >= 6 and raw != DEFAULT_DEV_JWT_SECRET:
            values.append(raw)
    return tuple(values)


def _redact_log_record(record: logging.LogRecord) -> None:
    """Sanitize a LogRecord's formatted message, exception traceback, and stack info in place."""
    active_secrets = _active_secret_values()
    try:
        rendered = record.getMessage()
    except Exception:
        rendered = str(record.msg)
    redacted_msg = redact_secrets(rendered, extra_secrets=active_secrets)
    if redacted_msg != rendered:
        record.msg = redacted_msg
        record.args = ()

    if record.exc_text:
        record.exc_text = redact_secrets(record.exc_text, extra_secrets=active_secrets)
    elif (
        isinstance(record.exc_info, tuple)
        and len(record.exc_info) == 3
        and record.exc_info[0] is not None
    ):
        try:
            formatted_exc = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
        except Exception:
            formatted_exc = ""
        if formatted_exc:
            redacted_exc = redact_secrets(formatted_exc, extra_secrets=active_secrets)
            if redacted_exc != formatted_exc:
                record.exc_text = redacted_exc

    if isinstance(record.stack_info, str) and record.stack_info:
        record.stack_info = redact_secrets(record.stack_info, extra_secrets=active_secrets)


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs secrets from messages, args, and tracebacks before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        _redact_log_record(record)
        return True


_LOG_RECORD_FACTORY_INSTALLED = False
_PREVIOUS_LOG_RECORD_FACTORY = None


def _attach_filter_idempotent(target: logging.Filterer) -> None:
    if not any(isinstance(flt, SecretRedactingFilter) for flt in target.filters):
        target.addFilter(SecretRedactingFilter())


def install_secret_log_filters(handler: logging.Handler | None = None) -> None:
    """Install secret redaction across propagated child loggers, handlers, and LogRecord creation.

    Python's logging module does not invoke ancestor logger filters when child loggers
    (such as ``httpcore.http11`` or ``app.modules.planning.planning_service``) propagate
    records to root or parent handlers. Wrapping the LogRecord factory guarantees every
    emitted record is sanitized before reaching any existing or future handler, while
    handler-level filters provide defense-in-depth for manually constructed records.
    """
    global _LOG_RECORD_FACTORY_INSTALLED, _PREVIOUS_LOG_RECORD_FACTORY

    if not getattr(logging.getLogRecordFactory(), "_tripwise_secret_redacting", False):
        prev_factory = logging.getLogRecordFactory()
        _PREVIOUS_LOG_RECORD_FACTORY = prev_factory

        def _secret_redacting_record_factory(*args, **kwargs):
            record = prev_factory(*args, **kwargs)
            _redact_log_record(record)
            return record

        _secret_redacting_record_factory._tripwise_secret_redacting = True  # type: ignore[attr-defined]
        logging.setLogRecordFactory(_secret_redacting_record_factory)
        _LOG_RECORD_FACTORY_INSTALLED = True

    if handler is not None:
        _attach_filter_idempotent(handler)
        return

    root_logger = logging.getLogger()
    for root_handler in root_logger.handlers:
        _attach_filter_idempotent(root_handler)

    for logger_name in ("httpx", "httpcore", "app"):
        target_logger = logging.getLogger(logger_name)
        _attach_filter_idempotent(target_logger)
        for logger_handler in target_logger.handlers:
            _attach_filter_idempotent(logger_handler)


install_secret_log_filters()
