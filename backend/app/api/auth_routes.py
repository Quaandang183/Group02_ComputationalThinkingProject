"""Registration, login, profile management and safe account deletion endpoints."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, status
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
    Trip,
    TripMember,
    TripSettlement,
    User,
    UserFavorite,
    UserProfile,
)
from app.database.queries import create_user, get_user_by_email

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

    token = create_access_token({"sub": user.id})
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
    token = create_access_token({"sub": user.id})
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
