"""Registration, login, profile management and safe account deletion endpoints."""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash, verify_password
from app.database.connection import get_db
from app.database.models import (
    ActivityCheckin,
    Expense,
    ExpenseSplit,
    Notification,
    PasswordResetChallenge,
    Trip,
    TripMember,
    TripSettlement,
    User,
    UserFavorite,
    UserProfile,
)
from app.database.queries import create_user, get_user_by_email
from app.utils.email_service import (
    EmailDeliveryError,
    EmailNotConfiguredError,
    is_email_configured,
    send_password_reset_otp_email,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_SAFE_RELATIVE_AVATAR_RE = re.compile(
    r"^(?:\.\./\.\./images/avatars/|/images/avatars/|images/avatars/)[A-Za-z0-9._-]+\.(?:png|jpg|jpeg|webp|gif|svg)$",
    re.IGNORECASE,
)
_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$", "$2$")
_ALLOWED_LANGUAGES = ("vi-VN", "en-US", "vi", "en")
_ALLOWED_CURRENCIES = ("VND", "USD")


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _has_usable_local_password(hashed_password: str | None) -> bool:
    if not isinstance(hashed_password, str):
        return False
    cleaned = hashed_password.strip()
    if not cleaned:
        return False
    return cleaned.startswith(_BCRYPT_PREFIXES)


def _clean_string_list(values: list[str] | None, *, field_label: str, max_items: int = 20, max_len: int = 80) -> list[str] | None:
    if values is None:
        return None
    if len(values) > max_items:
        raise ValueError(f"{field_label} tối đa {max_items} mục.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise ValueError(f"Mỗi mục trong {field_label} phải là chuỗi ký tự.")
        item = raw.strip()
        if not item:
            raise ValueError(f"Không được để mục trống trong {field_label}.")
        if len(item) > max_len:
            raise ValueError(f"Mỗi mục trong {field_label} tối đa {max_len} ký tự.")
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    return cleaned


def _validate_avatar_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 1000:
        raise ValueError("avatar_url tối đa 1000 ký tự.")
    if any(ch in cleaned for ch in ("\r", "\n", "\t", " ", "<", ">", '"', "'", "`")):
        raise ValueError("avatar_url chứa ký tự không hợp lệ.")
    low = cleaned.lower()
    if low.startswith(("javascript:", "vbscript:", "data:", "file:", "ftp:", "//")):
        raise ValueError("avatar_url không hỗ trợ giao thức này.")
    if _SAFE_RELATIVE_AVATAR_RE.match(cleaned):
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc and not parsed.username and not parsed.password:
        return cleaned
    raise ValueError("avatar_url phải là URL http(s) hợp lệ hoặc đường dẫn ảnh avatar mặc định của hệ thống.")


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, min_length=1, max_length=100)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ProfilePreferencesPublic(BaseModel):
    travel_styles: list[str] = Field(default_factory=list)
    food_preferences: list[str] = Field(default_factory=list)
    budget_level: str = "Trung bình"
    disliked_tags: list[str] = Field(default_factory=list)
    language: str = "vi-VN"
    currency: str = "VND"


class ProfilePreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    travel_styles: list[str] | None = None
    food_preferences: list[str] | None = None
    budget_level: str | None = Field(default=None, min_length=1, max_length=50)
    disliked_tags: list[str] | None = None
    language: Literal["vi-VN", "en-US", "vi", "en"] | None = None
    currency: Literal["VND", "USD"] | None = None

    @field_validator("travel_styles")
    @classmethod
    def check_travel_styles(cls, v: list[str] | None) -> list[str] | None:
        return _clean_string_list(v, field_label="travel_styles")

    @field_validator("food_preferences")
    @classmethod
    def check_food_preferences(cls, v: list[str] | None) -> list[str] | None:
        return _clean_string_list(v, field_label="food_preferences")

    @field_validator("disliked_tags")
    @classmethod
    def check_disliked_tags(cls, v: list[str] | None) -> list[str] | None:
        return _clean_string_list(v, field_label="disliked_tags")

    @field_validator("budget_level")
    @classmethod
    def check_budget_level(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("budget_level không được để trống.")
        return cleaned


class UpdateProfileRequest(BaseModel):
    """Partial user profile update schema (extra='forbid' prevents mass assignment)."""

    model_config = ConfigDict(extra="forbid")
    full_name: str | None = None
    email: EmailStr | None = None
    bio: str | None = None
    avatar_url: str | None = None
    preferences: ProfilePreferencesUpdate | None = None
    current_password: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("full_name")
    @classmethod
    def check_full_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Họ tên không được để trống.")
        if len(cleaned) > 100:
            raise ValueError("Họ tên tối đa 100 ký tự.")
        return cleaned

    @field_validator("bio")
    @classmethod
    def check_bio(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) > 500:
            raise ValueError("Giới thiệu (bio) tối đa 500 ký tự.")
        return cleaned

    @field_validator("avatar_url")
    @classmethod
    def check_avatar_url(cls, v: str | None) -> str | None:
        return _validate_avatar_url(v)


class DeleteAccountRequest(BaseModel):
    """Re-authenticated account deletion request."""

    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=128)


class ChangePasswordRequest(BaseModel):
    """Authenticated password change payload."""

    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str | None = Field(default=None, max_length=128)


class ForgotPasswordRequest(BaseModel):
    """Step 1 OTP request payload (matches Frontend auth.service.js)."""

    model_config = ConfigDict(extra="forbid")
    method: Literal["email", "phone"] = "email"
    contact: str = Field(..., min_length=1, max_length=255)


class VerifyResetOtpRequest(BaseModel):
    """Step 2 6-digit OTP verification payload."""

    model_config = ConfigDict(extra="forbid")
    contact: str = Field(..., min_length=1, max_length=255)
    otp: str = Field(..., min_length=6, max_length=12)


class ResetPasswordRequest(BaseModel):
    """Step 3 single-use password reset completion payload."""

    model_config = ConfigDict(extra="forbid")
    contact: str = Field(..., min_length=1, max_length=255)
    reset_token: str | None = Field(default=None, max_length=512)
    otp: str | None = Field(default=None, max_length=12)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str | None = Field(default=None, max_length=128)


class UserPublic(BaseModel):
    id: str
    email: EmailStr
    full_name: str | None = None
    avatar_url: str | None = None
    bio: str = ""
    created_at: str | None = None
    preferences: ProfilePreferencesPublic = Field(default_factory=ProfilePreferencesPublic)

    @classmethod
    def from_user(cls, user: User) -> "UserPublic":
        profile = user.profile
        prefs = ProfilePreferencesPublic(
            travel_styles=list(profile.travel_styles or []) if profile else [],
            food_preferences=list(profile.food_preferences or []) if profile else [],
            budget_level=(profile.budget_level or "Trung bình") if profile else "Trung bình",
            disliked_tags=list(profile.disliked_tags or []) if profile else [],
            language=(profile.language or "vi-VN") if profile else "vi-VN",
            currency=(profile.currency or "VND") if profile else "VND",
        )
        return cls(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            avatar_url=user.avatar_url,
            bio=(profile.bio or "") if profile else "",
            created_at=_iso_utc(user.created_at),
            preferences=prefs,
        )


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserPublic


_PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_GOOGLE_OAUTH_SENTINEL_PREFIX = "!oauth:google:"
_OAUTH_HTTP_TIMEOUT = httpx.Timeout(connect=6.0, read=10.0, write=6.0, pool=4.0)


class GoogleAuthRequest(BaseModel):
    """Server-side verified Google Sign-In payload (single documented Supabase PKCE flow)."""

    model_config = ConfigDict(extra="forbid")
    code: str = Field(..., min_length=4, max_length=2048)
    code_verifier: str = Field(..., min_length=43, max_length=128)

    @field_validator("code")
    @classmethod
    def check_code(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 4:
            raise ValueError("Mã xác thực PKCE (code) không hợp lệ.")
        return cleaned

    @field_validator("code_verifier")
    @classmethod
    def check_code_verifier(cls, v: str) -> str:
        cleaned = v.strip()
        if not _PKCE_VERIFIER_RE.match(cleaned):
            raise ValueError("Mã PKCE code_verifier không đúng chuẩn RFC 7636 (43–128 ký tự hợp lệ).")
        return cleaned


def _is_google_oauth_enabled() -> bool:
    return bool(getattr(settings, "GOOGLE_OAUTH_ENABLED", False))


def get_google_auth_config_impl() -> dict[str, Any]:
    """Return strictly non-sensitive public Google Sign-In configuration (never exposes secrets/keys)."""
    supabase_url = str(getattr(settings, "SUPABASE_URL", "") or "").strip().rstrip("/")
    anon_key = str(getattr(settings, "SUPABASE_ANON_KEY", "") or "").strip()
    enabled = bool(_is_google_oauth_enabled() and supabase_url and anon_key)
    provider = "supabase_pkce" if enabled else "disabled"
    scheme = str(getattr(settings, "MOBILE_DEEP_LINK_SCHEME", "tripwise://") or "tripwise://").strip()
    if not scheme.endswith("://"):
        scheme = scheme.rstrip("/") + "://"
    return {
        "enabled": enabled,
        "provider": provider,
        "authorize_url": f"{supabase_url}/auth/v1/authorize" if enabled else None,
        "redirect_uri_android": f"{scheme}auth/callback",
        "apple_enabled": False,
        "requires_setup": not enabled,
    }


def _extract_verified_google_user_from_supabase(user_obj: Any) -> dict[str, Any]:
    """Extract trusted Google identity strictly from server-authoritative Supabase fields.

    NEVER relies on user-editable `user_metadata.email_verified`.
    Requires:
    1. An explicit `identities[]` record with `provider == "google"`.
    2. A stable Google provider subject (`identity.id` or `identity_data.sub`), never falling back to `user.id`.
    3. Server-verified `email_confirmed_at` on the core Supabase user object, and `identity_data.email_verified` not False.
    4. Consistent non-empty email between core user object and Google identity data.
    """
    if not isinstance(user_obj, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "MALFORMED_PROVIDER_RESPONSE", "message": "Dữ liệu xác thực từ nhà cung cấp Google không đúng định dạng."},
        )

    identities = user_obj.get("identities")
    google_identity = None
    if isinstance(identities, list):
        for ident in identities:
            if isinstance(ident, dict) and str(ident.get("provider") or "").strip().lower() == "google":
                google_identity = ident
                break
    if google_identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "PROVIDER_MISMATCH", "message": "Phiên xác thực không có danh tính Google hợp lệ."},
        )

    identity_data = google_identity.get("identity_data")
    if not isinstance(identity_data, dict):
        identity_data = {}

    # Stable Google provider subject only (never fall back to Supabase user_obj["id"]).
    provider_sub = str(
        google_identity.get("id")
        or identity_data.get("sub")
        or identity_data.get("provider_id")
        or ""
    ).strip()
    if not provider_sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_GOOGLE_IDENTITY", "message": "Không tìm thấy mã định danh Google ổn định cho phiên này."},
        )

    core_email = str(user_obj.get("email") or "").strip().lower()
    ident_email = str(identity_data.get("email") or "").strip().lower()
    if core_email and ident_email and core_email != ident_email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "IDENTITY_EMAIL_MISMATCH", "message": "Email định danh Google không khớp với phiên xác thực."},
        )
    email = core_email or ident_email

    # Trust ONLY server-authoritative email confirmation (never user-editable user_metadata.email_verified).
    email_confirmed_at = user_obj.get("email_confirmed_at")
    has_confirmed_timestamp = isinstance(email_confirmed_at, str) and bool(email_confirmed_at.strip())
    ident_email_verified = identity_data.get("email_verified")
    provider_explicitly_unverified = ident_email_verified is False or (
        isinstance(ident_email_verified, str) and ident_email_verified.strip().lower() == "false"
    )
    if not email or not has_confirmed_timestamp or provider_explicitly_unverified:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNVERIFIED_GOOGLE_EMAIL", "message": "Tài khoản Google chưa được xác minh email hợp lệ."},
        )

    # Display metadata (non-security profile fields only)
    user_meta = user_obj.get("user_metadata") if isinstance(user_obj.get("user_metadata"), dict) else {}
    full_name_raw = str(
        identity_data.get("full_name")
        or identity_data.get("name")
        or user_meta.get("full_name")
        or user_meta.get("name")
        or ""
    ).strip()
    avatar_raw = str(
        identity_data.get("avatar_url")
        or identity_data.get("picture")
        or user_meta.get("avatar_url")
        or user_meta.get("picture")
        or ""
    ).strip() or None
    return {
        "sub": provider_sub[:128],
        "email": email,
        "full_name": full_name_raw[:100] or None,
        "avatar_url": avatar_raw,
    }


def _verify_supabase_pkce_code(code: str, code_verifier: str) -> dict[str, Any]:
    """Exchange single-use Supabase PKCE authorization code and fetch server-verified user object."""
    supabase_url = str(getattr(settings, "SUPABASE_URL", "") or "").strip().rstrip("/")
    anon_key = str(getattr(settings, "SUPABASE_ANON_KEY", "") or "").strip()
    if not supabase_url or not anon_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "GOOGLE_OAUTH_NOT_CONFIGURED", "message": "Đăng nhập Google chưa được cấu hình trên máy chủ."},
        )
    try:
        with httpx.Client(timeout=_OAUTH_HTTP_TIMEOUT) as client:
            token_resp = client.post(
                f"{supabase_url}/auth/v1/token?grant_type=pkce",
                headers={"apikey": anon_key, "Content-Type": "application/json"},
                json={"auth_code": code, "code_verifier": code_verifier},
            )
    except httpx.HTTPError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "GOOGLE_PROVIDER_UNAVAILABLE", "message": "Không thể kết nối dịch vụ xác thực Google lúc này."},
        ) from None

    if token_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_OAUTH_CODE", "message": "Mã xác thực Google không hợp lệ, đã dùng hoặc đã hết hạn."},
        )

    try:
        token_data = token_resp.json() if token_resp.content else None
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "MALFORMED_PROVIDER_RESPONSE", "message": "Phản hồi đổi mã xác thực Google không đúng định dạng."},
        ) from None

    access_token = str(token_data.get("access_token") or "").strip() if isinstance(token_data, dict) else ""
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "MALFORMED_PROVIDER_RESPONSE", "message": "Không nhận được phiên xác thực hợp lệ từ Google."},
        )

    try:
        with httpx.Client(timeout=_OAUTH_HTTP_TIMEOUT) as client:
            user_resp = client.get(
                f"{supabase_url}/auth/v1/user",
                headers={"apikey": anon_key, "Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "GOOGLE_PROVIDER_UNAVAILABLE", "message": "Không thể xác minh thông tin người dùng Google lúc này."},
        ) from None

    if user_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_GOOGLE_SESSION", "message": "Phiên xác thực Google không hợp lệ hoặc đã hết hạn."},
        )

    try:
        user_obj = user_resp.json() if user_resp.content else None
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "MALFORMED_PROVIDER_RESPONSE", "message": "Dữ liệu tài khoản từ nhà cung cấp Google không đúng định dạng."},
        ) from None

    return _extract_verified_google_user_from_supabase(user_obj)


def google_login_impl(payload: GoogleAuthRequest, db: Session) -> TokenResponse:
    """Verify Google PKCE code server-side and issue TripWise JWT without unsafe auto-linking."""
    # Mandatory master switch checked BEFORE any external HTTP call or database access.
    if not _is_google_oauth_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "GOOGLE_OAUTH_DISABLED",
                "message": "Đăng nhập bằng Google hiện chưa được kích hoạt trên máy chủ.",
            },
        )

    identity = _verify_supabase_pkce_code(payload.code, payload.code_verifier)

    expected_sentinel = f"{_GOOGLE_OAUTH_SENTINEL_PREFIX}{identity['sub']}"
    safe_avatar: str | None = None
    if identity.get("avatar_url"):
        try:
            safe_avatar = _validate_avatar_url(identity["avatar_url"])
        except ValueError:
            safe_avatar = None

    existing = get_user_by_email(db, identity["email"])
    if existing is not None:
        # Strict security guard: NEVER silently link a Google login onto an existing local-password
        # account or a different Google provider subject.
        if _has_usable_local_password(existing.hashed_password) or existing.hashed_password != expected_sentinel:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ACCOUNT_LINKING_REQUIRED",
                    "message": "Email này đã được đăng ký bằng phương thức khác (mật khẩu cục bộ). Vui lòng đăng nhập bằng Email & Mật khẩu để bảo vệ tài khoản.",
                },
            )
        user = existing
    else:
        try:
            user = create_user(
                db,
                email=identity["email"],
                hashed_password=expected_sentinel,
                full_name=identity.get("full_name"),
            )
            if safe_avatar:
                user.avatar_url = safe_avatar
                db.commit()
                db.refresh(user)
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ACCOUNT_LINKING_REQUIRED",
                    "message": "Email này đã tồn tại trên hệ thống. Vui lòng đăng nhập bằng phương thức đã đăng ký.",
                },
            ) from exc

    token = create_access_token({"sub": user.id, "tv": int(getattr(user, "token_version", 0) or 0)})
    return TokenResponse(access_token=token, user=UserPublic.from_user(user))


def update_me_impl(payload: UpdateProfileRequest, db: Session, current_user: User) -> UserPublic:
    """Partial update of authenticated user & UserProfile inside an atomic transaction."""
    fields_set = payload.model_fields_set

    try:
        profile = current_user.profile
        if profile is None:
            profile = UserProfile(
                user_id=current_user.id,
                bio="",
                travel_styles=[],
                food_preferences=[],
                budget_level="Trung bình",
                disliked_tags=[],
                language="vi-VN",
                currency="VND",
            )
            db.add(profile)
            db.flush()

        # Email change order (R05): verify re-authentication BEFORE checking email uniqueness
        # to prevent unauthenticated email enumeration via 409 vs 403 differentiation.
        if "email" in fields_set and payload.email is not None:
            new_email = str(payload.email).strip().lower()
            current_email = (current_user.email or "").strip().lower()
            if new_email != current_email:
                if not _has_usable_local_password(current_user.hashed_password):
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail={
                            "code": "REAUTH_NOT_SUPPORTED",
                            "message": "Tài khoản không có mật khẩu cục bộ chưa hỗ trợ đổi email đăng nhập trực tiếp.",
                        },
                    )
                if not payload.current_password:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail={
                            "code": "REAUTH_REQUIRED",
                            "message": "Thay đổi email đăng nhập yêu cầu xác nhận mật khẩu hiện tại (current_password).",
                        },
                    )
                try:
                    ok_pw = verify_password(payload.current_password, current_user.hashed_password)
                except (ValueError, TypeError):
                    ok_pw = False
                if not ok_pw:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail={
                            "code": "INVALID_PASSWORD",
                            "message": "Mật khẩu hiện tại không chính xác.",
                        },
                    )
                existing_owner = get_user_by_email(db, new_email)
                if existing_owner is not None and existing_owner.id != current_user.id:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "code": "EMAIL_ALREADY_EXISTS",
                            "message": "Email này đã được đăng ký bởi tài khoản khác.",
                        },
                    )
                current_user.email = new_email

        if "full_name" in fields_set and payload.full_name is not None:
            current_user.full_name = payload.full_name

        if "avatar_url" in fields_set:
            current_user.avatar_url = payload.avatar_url

        if "bio" in fields_set:
            profile.bio = payload.bio if payload.bio is not None else ""

        if "preferences" in fields_set and payload.preferences is not None:
            pref_set = payload.preferences.model_fields_set
            if "travel_styles" in pref_set and payload.preferences.travel_styles is not None:
                profile.travel_styles = list(payload.preferences.travel_styles)
            if "food_preferences" in pref_set and payload.preferences.food_preferences is not None:
                profile.food_preferences = list(payload.preferences.food_preferences)
            if "budget_level" in pref_set and payload.preferences.budget_level is not None:
                profile.budget_level = payload.preferences.budget_level
            if "disliked_tags" in pref_set and payload.preferences.disliked_tags is not None:
                profile.disliked_tags = list(payload.preferences.disliked_tags)
            if "language" in pref_set and payload.preferences.language is not None:
                profile.language = payload.preferences.language
            if "currency" in pref_set and payload.preferences.currency is not None:
                profile.currency = payload.preferences.currency

        db.commit()
        db.refresh(current_user)
        if current_user.profile is not None:
            db.refresh(current_user.profile)
    except HTTPException:
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "EMAIL_ALREADY_EXISTS",
                "message": "Email này đã được đăng ký bởi tài khoản khác.",
            },
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to update user profile (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "message": "Không thể cập nhật hồ sơ lúc này."},
        ) from exc

    return UserPublic.from_user(current_user)


def _lock_user_for_delete(db: Session, user_id: str) -> User | None:
    """Acquire an exclusive row lock on User before running final dependency checks & delete.

    - PostgreSQL: `SELECT ... FOR UPDATE` conflicts with `FOR KEY SHARE` locks taken by
      concurrent FK inserts into `trips`, `trip_members`, `expenses`, `expense_splits`,
      `activity_checkins`, and `trip_settlements`, preventing TOCTOU cascade deletion.
    - SQLite: upgrades the transaction to an immediate write lock before checking blockers.
    """
    if db.get_bind().dialect.name == "sqlite":
        db.query(User).filter(User.id == user_id).update({User.id: User.id}, synchronize_session=False)
    return db.query(User).filter(User.id == user_id).with_for_update().populate_existing().first()


def delete_me_impl(payload: DeleteAccountRequest | None, db: Session, current_user: User) -> dict[str, bool]:
    """Safely delete authenticated account only after password re-auth and locked dependency checks."""
    # Phase 1 (outside write lock): validate password via bcrypt without holding DB row locks.
    if not _has_usable_local_password(current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "OAUTH_REAUTH_UNSUPPORTED",
                "message": "Tài khoản đăng nhập qua OAuth hoặc không có mật khẩu cục bộ chưa hỗ trợ tự xóa vì chưa có xác thực lại OAuth.",
            },
        )

    if payload is None or not payload.password or not payload.password.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "PASSWORD_REQUIRED",
                "message": "Vui lòng nhập mật khẩu hiện tại để xác nhận xóa tài khoản.",
            },
        )

    try:
        password_ok = verify_password(payload.password, current_user.hashed_password)
    except (ValueError, TypeError):
        password_ok = False
    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INVALID_PASSWORD",
                "message": "Mật khẩu xác nhận không chính xác.",
            },
        )

    uid = current_user.id
    expected_pw_hash = current_user.hashed_password

    # Phase 2 (short locked transaction): lock User row, re-verify state, check blockers, delete atomically.
    try:
        locked_user = _lock_user_for_delete(db, uid)
        if locked_user is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tài khoản không còn tồn tại hoặc đã bị vô hiệu hóa.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if locked_user.hashed_password != expected_pw_hash:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "CONCURRENT_MODIFICATION",
                    "message": "Thông tin bảo mật tài khoản vừa thay đổi. Vui lòng thử lại.",
                },
            )

        # Guard against ON DELETE CASCADE destroying group trips, memberships, expenses, splits, checkins, or settlements.
        owned_trips = db.query(Trip.id).filter(Trip.owner_id == uid).count()
        memberships = db.query(TripMember.id).filter(TripMember.user_id == uid).count()
        expenses_paid = db.query(Expense.id).filter(Expense.payer_id == uid).count()
        expense_splits = db.query(ExpenseSplit.id).filter(ExpenseSplit.user_id == uid).count()
        checkins = db.query(ActivityCheckin.id).filter(ActivityCheckin.user_id == uid).count()
        settlements = (
            db.query(TripSettlement.id)
            .filter(
                or_(
                    TripSettlement.from_user_id == uid,
                    TripSettlement.to_user_id == uid,
                    TripSettlement.confirmed_by_user_id == uid,
                )
            )
            .count()
        )

        blockers: dict[str, int] = {}
        if owned_trips:
            blockers["owned_trips"] = owned_trips
        if memberships:
            blockers["trip_memberships"] = memberships
        if expenses_paid:
            blockers["expenses"] = expenses_paid
        if expense_splits:
            blockers["expense_splits"] = expense_splits
        if checkins:
            blockers["activity_checkins"] = checkins
        if settlements:
            blockers["settlements"] = settlements

        if blockers:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ACCOUNT_HAS_ACTIVE_DATA",
                    "message": "Không thể xóa tài khoản vì vẫn còn chuyến đi, tư cách thành viên nhóm hoặc lịch sử tài chính cần được bảo toàn.",
                    "blocking_reasons": blockers,
                },
            )

        db.query(UserFavorite).filter(UserFavorite.user_id == uid).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.user_id == uid).delete(synchronize_session=False)
        db.query(UserProfile).filter(UserProfile.user_id == uid).delete(synchronize_session=False)
        db.delete(locked_user)
        db.commit()
    except HTTPException:
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ACCOUNT_HAS_ACTIVE_DATA",
                "message": "Không thể xóa tài khoản vì phát sinh dữ liệu liên kết cần bảo toàn.",
            },
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to delete account cleanly (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "message": "Không thể xóa tài khoản lúc này. Dữ liệu đã được giữ nguyên."},
        ) from exc

    return {"deleted": True}


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _derive_reset_hmac_key() -> bytes:
    custom_secret = str(getattr(settings, "PASSWORD_RESET_SECRET", "") or "").strip()
    if custom_secret:
        return custom_secret.encode("utf-8")
    base_key = str(getattr(settings, "JWT_SECRET_KEY", "") or "").encode("utf-8")
    return hmac.new(base_key, b"tripwise:password-reset:v1", hashlib.sha256).digest()


def _reset_hmac_hex(purpose: str, value: str) -> str:
    key = _derive_reset_hmac_key()
    msg = f"{purpose}:{value}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _normalize_email_strict(raw_contact: str) -> str:
    cleaned = str(raw_contact or "").strip().lower()
    if not cleaned or "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "VALIDATION_ERROR", "message": "Vui lòng nhập địa chỉ email hợp lệ."},
        )
    if len(cleaned) > 255 or any(ch.isspace() for ch in cleaned):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "VALIDATION_ERROR", "message": "Vui lòng nhập địa chỉ email hợp lệ."},
        )
    return cleaned


_RESET_IP_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_RESET_IP_LOCK = threading.Lock()
_RESET_IP_WINDOW_SECONDS = 600
_RESET_IP_MAX_REQUESTS = 10


def _reset_client_ip(request: Request | None) -> str:
    if request is None:
        return "unknown"
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return str(host or "unknown")[:64]


def _enforce_reset_ip_rate_limit(request: Request | None, scope: str = "request", max_requests: int = _RESET_IP_MAX_REQUESTS) -> str:
    ip = _reset_client_ip(request)
    bucket_key = f"{scope}:{ip}"
    now_mono = time.monotonic()
    with _RESET_IP_LOCK:
        dq = _RESET_IP_BUCKETS[bucket_key]
        while dq and now_mono - dq[0] >= _RESET_IP_WINDOW_SECONDS:
            dq.popleft()
        if len(dq) >= max_requests:
            retry_after = max(1, int(_RESET_IP_WINDOW_SECONDS - (now_mono - dq[0])))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "RATE_LIMIT_EXCEEDED",
                    "message": "Bạn đang thao tác quá nhanh. Vui lòng thử lại sau ít phút.",
                    "retry_after": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )
        dq.append(now_mono)
    return ip


def _lock_user_row(db: Session, user_id: str) -> User | None:
    if db.get_bind().dialect.name == "sqlite":
        db.query(User).filter(User.id == user_id).update({User.id: User.id}, synchronize_session=False)
    return db.query(User).filter(User.id == user_id).with_for_update().populate_existing().first()


def _lock_challenge_row(db: Session, challenge_id: str) -> PasswordResetChallenge | None:
    if db.get_bind().dialect.name == "sqlite":
        db.query(PasswordResetChallenge).filter(PasswordResetChallenge.id == challenge_id).update(
            {PasswordResetChallenge.id: PasswordResetChallenge.id}, synchronize_session=False
        )
    return (
        db.query(PasswordResetChallenge)
        .filter(PasswordResetChallenge.id == challenge_id)
        .with_for_update()
        .populate_existing()
        .first()
    )


def _invalidate_open_challenges(db: Session, *, email_hash: str | None = None, user_id: str | None = None, now: datetime) -> None:
    query = db.query(PasswordResetChallenge).filter(
        PasswordResetChallenge.consumed_at.is_(None),
        PasswordResetChallenge.invalidated_at.is_(None),
    )
    if email_hash and user_id:
        query = query.filter(or_(PasswordResetChallenge.email_hash == email_hash, PasswordResetChallenge.user_id == user_id))
    elif email_hash:
        query = query.filter(PasswordResetChallenge.email_hash == email_hash)
    elif user_id:
        query = query.filter(PasswordResetChallenge.user_id == user_id)
    else:
        return
    query.update({PasswordResetChallenge.invalidated_at: now}, synchronize_session=False)


def change_password_impl(payload: ChangePasswordRequest, db: Session, current_user: User) -> dict[str, Any]:
    """Change authenticated user's password securely and revoke all previous JWT sessions."""
    if not _has_usable_local_password(current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "OAUTH_PASSWORD_UNSUPPORTED",
                "message": "Tài khoản đăng nhập qua Google chưa có mật khẩu nội bộ để thay đổi.",
            },
        )

    if payload.confirm_password is not None and payload.new_password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "PASSWORD_CONFIRM_MISMATCH",
                "message": "Xác nhận mật khẩu mới chưa khớp.",
            },
        )

    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "NEW_PASSWORD_SAME",
                "message": "Mật khẩu mới phải khác mật khẩu hiện tại.",
            },
        )

    # Verify current password outside write lock (use 403 so Frontend api-client does not force logout on typo).
    try:
        current_ok = verify_password(payload.current_password, current_user.hashed_password)
    except (ValueError, TypeError):
        current_ok = False
    if not current_ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INVALID_CURRENT_PASSWORD",
                "message": "Mật khẩu hiện tại không chính xác. Vui lòng thử lại.",
            },
        )

    uid = current_user.id
    expected_hash = current_user.hashed_password
    new_hash = get_password_hash(payload.new_password)
    now = datetime.now(timezone.utc)

    try:
        locked_user = _lock_user_row(db, uid)
        if locked_user is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tài khoản không còn tồn tại hoặc đã bị vô hiệu hóa.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if locked_user.hashed_password != expected_hash:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "CONCURRENT_MODIFICATION",
                    "message": "Thông tin bảo mật tài khoản vừa thay đổi. Vui lòng thử lại.",
                },
            )
        locked_user.hashed_password = new_hash
        locked_user.token_version = int(getattr(locked_user, "token_version", 0) or 0) + 1
        _invalidate_open_challenges(db, user_id=uid, now=now)
        db.commit()
        new_token_version = int(locked_user.token_version)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to change password (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "message": "Không thể cập nhật mật khẩu lúc này."},
        ) from exc

    new_token = create_access_token({"sub": uid, "tv": new_token_version})
    return {
        "updated": True,
        "message": "Đã cập nhật mật khẩu thành công.",
        "access_token": new_token,
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    }


def forgot_password_impl(payload: ForgotPasswordRequest, request: Request, db: Session) -> dict[str, Any]:
    """Step 1: Issue a 6-digit OTP over SMTP with anti-enumeration, cooldown, and keyed HMAC storage."""
    if payload.method != "email":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "PHONE_RECOVERY_UNSUPPORTED",
                "message": "Hệ thống hiện chỉ hỗ trợ khôi phục mật khẩu qua email.",
            },
        )

    email = _normalize_email_strict(payload.contact)

    # Check SMTP configuration before querying user existence (prevents enumeration & never fakes success).
    if not is_email_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "EMAIL_NOT_CONFIGURED",
                "message": "Dịch vụ gửi email khôi phục mật khẩu chưa được cấu hình trên máy chủ. Vui lòng liên hệ quản trị viên.",
            },
        )

    client_ip = _enforce_reset_ip_rate_limit(request, scope="forgot")
    now = datetime.now(timezone.utc)
    ttl_seconds = int(getattr(settings, "PASSWORD_RESET_OTP_TTL_SECONDS", 300) or 300)
    cooldown_seconds = int(getattr(settings, "PASSWORD_RESET_RESEND_COOLDOWN_SECONDS", 60) or 60)
    max_attempts = int(getattr(settings, "PASSWORD_RESET_MAX_ATTEMPTS", 5) or 5)
    email_hash = _reset_hmac_hex("email", email)

    # Enforce per-account resend cooldown uniformly for BOTH existing and unknown emails.
    latest_challenge = (
        db.query(PasswordResetChallenge)
        .filter(PasswordResetChallenge.email_hash == email_hash)
        .order_by(PasswordResetChallenge.created_at.desc())
        .first()
    )
    if latest_challenge is not None:
        created_utc = _as_utc(latest_challenge.created_at)
        if created_utc is not None:
            elapsed = (now - created_utc).total_seconds()
            if elapsed < cooldown_seconds:
                retry_after = max(1, int(cooldown_seconds - elapsed + 0.999))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "OTP_RESEND_COOLDOWN",
                        "message": f"Vui lòng đợi {retry_after} giây trước khi yêu cầu mã xác thực mới.",
                        "retry_after": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )

    user = get_user_by_email(db, email)
    eligible_user = user if (user is not None and _has_usable_local_password(user.hashed_password)) else None

    challenge_id = str(secrets.token_hex(16))
    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    if eligible_user is not None:
        otp_hash = _reset_hmac_hex("otp", f"{challenge_id}:{otp_code}")
    else:
        # Random unreachable digest so unknown/Google-only rows still track cooldown without valid OTP.
        otp_hash = _reset_hmac_hex("otp_dummy", secrets.token_hex(24))

    if eligible_user is not None:
        try:
            send_password_reset_otp_email(email, otp_code, expires_minutes=max(1, ttl_seconds // 60))
        except EmailNotConfiguredError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "EMAIL_NOT_CONFIGURED",
                    "message": "Dịch vụ gửi email khôi phục mật khẩu chưa được cấu hình trên máy chủ. Vui lòng liên hệ quản trị viên.",
                },
            ) from None
        except EmailDeliveryError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "EMAIL_DELIVERY_FAILED",
                    "message": "Không thể gửi email xác thực lúc này. Vui lòng thử lại sau ít phút.",
                },
            ) from None

    try:
        # Invalidate all prior open OTP challenges for this email before saving the new one.
        _invalidate_open_challenges(db, email_hash=email_hash, now=now)
        db.add(
            PasswordResetChallenge(
                id=challenge_id,
                user_id=eligible_user.id if eligible_user is not None else None,
                email_hash=email_hash,
                otp_hash=otp_hash,
                expires_at=now + timedelta(seconds=ttl_seconds),
                invalidated_at=None if eligible_user is not None else now,
                attempt_count=0,
                max_attempts=max_attempts,
                request_ip=client_ip,
                created_at=now,
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to persist password reset challenge (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "message": "Không thể khởi tạo yêu cầu khôi phục mật khẩu lúc này."},
        ) from exc

    # Identical generic response for existing, Google-only, and unknown emails (anti-enumeration; NEVER includes OTP).
    return {
        "sent": True,
        "method": "email",
        "contact": email,
        "expires_in": ttl_seconds,
        "resend_after": cooldown_seconds,
        "message": "Nếu email đã được đăng ký với mật khẩu nội bộ, mã xác thực gồm 6 chữ số đã được gửi tới hộp thư của bạn.",
    }


def verify_reset_otp_impl(payload: VerifyResetOtpRequest, request: Request, db: Session) -> dict[str, Any]:
    """Step 2: Verify 6-digit OTP atomically with attempt limit and issue single-use reset_token."""
    email = _normalize_email_strict(payload.contact)
    clean_otp = re.sub(r"\D", "", str(payload.otp or ""))
    if not re.fullmatch(r"\d{6}", clean_otp):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "VALIDATION_ERROR", "message": "Vui lòng nhập đủ 6 chữ số mã xác thực OTP."},
        )

    _enforce_reset_ip_rate_limit(request, scope="verify", max_requests=20)
    now = datetime.now(timezone.utc)
    email_hash = _reset_hmac_hex("email", email)
    token_ttl = int(getattr(settings, "PASSWORD_RESET_TOKEN_TTL_SECONDS", 600) or 600)

    candidate = (
        db.query(PasswordResetChallenge)
        .filter(
            PasswordResetChallenge.email_hash == email_hash,
            PasswordResetChallenge.consumed_at.is_(None),
            PasswordResetChallenge.invalidated_at.is_(None),
        )
        .order_by(PasswordResetChallenge.created_at.desc())
        .first()
    )
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "OTP_EXPIRED", "message": "Mã xác thực đã hết hạn hoặc không tồn tại. Vui lòng gửi lại mã mới."},
        )

    challenge = _lock_challenge_row(db, candidate.id)
    if challenge is None or challenge.consumed_at is not None or challenge.invalidated_at is not None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "OTP_EXPIRED", "message": "Mã xác thực đã hết hạn hoặc đã được sử dụng. Vui lòng gửi lại mã mới."},
        )

    if challenge.verified_at is not None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "OTP_ALREADY_USED", "message": "Mã xác thực đã được sử dụng. Vui lòng gửi lại mã mới nếu cần."},
        )

    expires_utc = _as_utc(challenge.expires_at)
    if expires_utc is None or now > expires_utc:
        challenge.invalidated_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "OTP_EXPIRED", "message": "Mã xác thực đã hết hạn. Vui lòng gửi lại mã mới."},
        )

    if int(challenge.attempt_count or 0) >= int(challenge.max_attempts or 5):
        challenge.invalidated_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "OTP_MAX_ATTEMPTS", "message": "Bạn đã nhập sai quá số lần cho phép. Vui lòng yêu cầu mã OTP mới."},
        )

    challenge.attempt_count = int(challenge.attempt_count or 0) + 1
    expected_hash = _reset_hmac_hex("otp", f"{challenge.id}:{clean_otp}")
    is_valid = bool(challenge.user_id) and hmac.compare_digest(expected_hash, str(challenge.otp_hash or ""))

    if not is_valid:
        if challenge.attempt_count >= int(challenge.max_attempts or 5):
            challenge.invalidated_at = now
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "OTP_MAX_ATTEMPTS", "message": "Bạn đã nhập sai quá số lần cho phép. Vui lòng yêu cầu mã OTP mới."},
            )
        remaining = max(0, int(challenge.max_attempts or 5) - challenge.attempt_count)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "INVALID_OTP",
                "message": f"Mã xác thực chưa đúng. Bạn còn {remaining} lần thử.",
            },
        )

    reset_token = secrets.token_urlsafe(32)
    challenge.reset_token_hash = _reset_hmac_hex("reset_token", f"{challenge.id}:{reset_token}")
    challenge.verified_at = now
    challenge.reset_token_expires_at = now + timedelta(seconds=token_ttl)
    db.commit()

    return {
        "verified": True,
        "contact": email,
        "reset_token": reset_token,
        "expires_in": token_ttl,
    }


def reset_password_impl(payload: ResetPasswordRequest, db: Session) -> dict[str, Any]:
    """Step 3: Atomically consume single-use reset_token, update password, and revoke all old sessions."""
    email = _normalize_email_strict(payload.contact)
    raw_token = str(payload.reset_token or "").strip()
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_RESET_TOKEN",
                "message": "Phiên đặt lại mật khẩu không hợp lệ hoặc đã hết hạn. Vui lòng thực hiện lại.",
            },
        )

    if payload.confirm_password is not None and payload.new_password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "PASSWORD_CONFIRM_MISMATCH",
                "message": "Xác nhận mật khẩu mới chưa khớp.",
            },
        )

    now = datetime.now(timezone.utc)
    email_hash = _reset_hmac_hex("email", email)

    candidate = (
        db.query(PasswordResetChallenge)
        .filter(
            PasswordResetChallenge.email_hash == email_hash,
            PasswordResetChallenge.verified_at.is_not(None),
            PasswordResetChallenge.consumed_at.is_(None),
            PasswordResetChallenge.invalidated_at.is_(None),
        )
        .order_by(PasswordResetChallenge.verified_at.desc())
        .first()
    )
    if candidate is None or not candidate.user_id or not candidate.reset_token_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_RESET_TOKEN",
                "message": "Phiên đặt lại mật khẩu không hợp lệ hoặc đã hết hạn. Vui lòng thực hiện lại.",
            },
        )

    expected_token_hash = _reset_hmac_hex("reset_token", f"{candidate.id}:{raw_token}")
    if not hmac.compare_digest(expected_token_hash, str(candidate.reset_token_hash)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_RESET_TOKEN",
                "message": "Phiên đặt lại mật khẩu không hợp lệ hoặc đã hết hạn. Vui lòng thực hiện lại.",
            },
        )

    token_exp = _as_utc(candidate.reset_token_expires_at)
    if token_exp is None or now > token_exp:
        locked_expired = _lock_challenge_row(db, candidate.id)
        if locked_expired is not None and locked_expired.consumed_at is None:
            locked_expired.invalidated_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "RESET_TOKEN_EXPIRED",
                "message": "Phiên đặt lại mật khẩu đã hết hạn. Vui lòng yêu cầu mã OTP mới.",
            },
        )

    user_check = db.query(User).filter(User.id == candidate.user_id).first()
    if user_check is None or _reset_hmac_hex("email", user_check.email.strip().lower()) != email_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_RESET_TOKEN",
                "message": "Phiên đặt lại mật khẩu không hợp lệ hoặc đã hết hạn. Vui lòng thực hiện lại.",
            },
        )

    if not _has_usable_local_password(user_check.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "OAUTH_PASSWORD_UNSUPPORTED",
                "message": "Tài khoản đăng nhập qua Google chưa hỗ trợ đặt lại mật khẩu nội bộ.",
            },
        )

    try:
        is_same = verify_password(payload.new_password, user_check.hashed_password)
    except (ValueError, TypeError):
        is_same = False
    if is_same:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "NEW_PASSWORD_SAME",
                "message": "Mật khẩu mới phải khác mật khẩu hiện tại.",
            },
        )

    new_hash = get_password_hash(payload.new_password)

    try:
        locked_challenge = _lock_challenge_row(db, candidate.id)
        if (
            locked_challenge is None
            or locked_challenge.consumed_at is not None
            or locked_challenge.invalidated_at is not None
            or locked_challenge.verified_at is None
            or not locked_challenge.reset_token_hash
        ):
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "RESET_TOKEN_ALREADY_USED",
                    "message": "Phiên đặt lại mật khẩu đã được sử dụng hoặc hết hiệu lực. Vui lòng thực hiện lại.",
                },
            )

        locked_exp = _as_utc(locked_challenge.reset_token_expires_at)
        if locked_exp is None or now > locked_exp:
            locked_challenge.invalidated_at = now
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "RESET_TOKEN_EXPIRED",
                    "message": "Phiên đặt lại mật khẩu đã hết hạn. Vui lòng yêu cầu mã OTP mới.",
                },
            )

        if not hmac.compare_digest(expected_token_hash, str(locked_challenge.reset_token_hash)):
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "INVALID_RESET_TOKEN",
                    "message": "Phiên đặt lại mật khẩu không hợp lệ hoặc đã hết hạn. Vui lòng thực hiện lại.",
                },
            )

        claimed = (
            db.query(PasswordResetChallenge)
            .filter(
                PasswordResetChallenge.id == locked_challenge.id,
                PasswordResetChallenge.consumed_at.is_(None),
                PasswordResetChallenge.invalidated_at.is_(None),
            )
            .update({PasswordResetChallenge.consumed_at: now}, synchronize_session=False)
        )
        if claimed != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "RESET_TOKEN_ALREADY_USED",
                    "message": "Phiên đặt lại mật khẩu đã được sử dụng. Vui lòng thực hiện lại.",
                },
            )

        locked_user = _lock_user_row(db, locked_challenge.user_id)
        if locked_user is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "INVALID_RESET_TOKEN",
                    "message": "Tài khoản không còn tồn tại.",
                },
            )

        locked_user.hashed_password = new_hash
        locked_user.token_version = int(getattr(locked_user, "token_version", 0) or 0) + 1
        _invalidate_open_challenges(db, email_hash=email_hash, user_id=locked_user.id, now=now)
        db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to reset password (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "INTERNAL_ERROR", "message": "Không thể đặt lại mật khẩu lúc này."},
        ) from exc

    return {
        "updated": True,
        "contact": email,
        "message": "Đặt lại mật khẩu thành công. Vui lòng đăng nhập lại bằng mật khẩu mới.",
    }


@router.post("/register", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    email = str(payload.email).strip().lower()
    if get_user_by_email(db, email):
        raise HTTPException(status_code=409, detail="Email này đã được đăng ký.")
    try:
        user = create_user(db, email, get_password_hash(payload.password), payload.full_name)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email này đã được đăng ký.") from exc
    return UserPublic.from_user(user)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = get_user_by_email(db, str(payload.email))
    valid_password = False
    if user and user.hashed_password:
        try:
            valid_password = verify_password(payload.password, user.hashed_password)
        except (ValueError, TypeError):
            valid_password = False
    if not user or not valid_password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email hoặc mật khẩu không chính xác.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token({"sub": user.id, "tv": int(getattr(user, "token_version", 0) or 0)})
    return TokenResponse(access_token=token, user=UserPublic.from_user(user))


@router.get("/google/config")
def google_auth_config():
    return get_google_auth_config_impl()


@router.post("/google", response_model=TokenResponse)
def google_login(payload: GoogleAuthRequest, db: Session = Depends(get_db)):
    return google_login_impl(payload, db)


@router.get("/me", response_model=UserPublic)
def me(current_user: User = Depends(get_current_user)):
    return UserPublic.from_user(current_user)


@router.put("/me", response_model=UserPublic)
def update_me(
    payload: UpdateProfileRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return update_me_impl(payload, db, current_user)


@router.delete("/me")
def delete_me(
    payload: DeleteAccountRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return delete_me_impl(payload, db, current_user)


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return change_password_impl(payload, db, current_user)


@router.post("/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    return forgot_password_impl(payload, request, db)


@router.post("/verify-reset-otp")
def verify_reset_otp(
    payload: VerifyResetOtpRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    return verify_reset_otp_impl(payload, request, db)


@router.post("/reset-password")
def reset_password(
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    return reset_password_impl(payload, db)
