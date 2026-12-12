"""
TRIPWISE - Core Security & Authentication Module (security.py)
Phụ trách:
1. Băm mật khẩu bằng Bcrypt (get_password_hash, verify_password).
2. Cấp phát & giải mã JWT Token (create_access_token, decode_access_token).
3. Rate Limiting phân tầng (SlowAPI) bảo vệ API và chống spam AI (HTTP 429).
4. Thiết lập CORS an toàn cho Mobile App và Web.
5. Middleware phân quyền thành viên nhóm (Trip Member Authorization).
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from limits import parse as parse_rate_limit
from passlib.context import CryptContext
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.connection import get_db

# ==============================================================================
# 1. BĂM MẬT KHẨU (BCRYPT PASSWORD HASHING)
# ==============================================================================
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Kiểm tra mật khẩu người dùng nhập có khớp với chuỗi băm Bcrypt trong DB không."""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Mã hóa mật khẩu bằng thuật toán Bcrypt trước khi lưu vào Database."""
    return pwd_context.hash(password)


# ==============================================================================
# 2. XÁC THỰC NGƯỜI DÙNG BẰNG JWT TOKEN
# ==============================================================================
security_bearer = HTTPBearer(auto_error=False)


def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Cấp phát JWT Access Token kèm thời gian hết hạn an toàn."""
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta is not None:
        if expires_delta.total_seconds() <= 0:
            raise ValueError("Thời hạn token (expires_delta) phải lớn hơn 0.")
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode.update({"exp": expire, "iat": now})
    encoded_jwt = jwt.encode(to_encode, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt


def decode_access_token(token: str) -> Dict[str, Any]:
    """Giải mã và kiểm tra tính hợp lệ của JWT Token. Bắt buộc có claim `exp` và `sub`."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token xác thực không hợp lệ.",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def get_current_user_id(credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer)) -> str:
    """Dependency trích xuất user_id từ Authorization Bearer Token trong Header."""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Yêu cầu đăng nhập để thực hiện hành động này.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không chứa thông tin định danh người dùng.",
        )
    return str(user_id)


# ==============================================================================
# 3. RATE LIMITING PHÂN TẦNG (SLOWAPI) & CẤU HÌNH CORS
# ==============================================================================
AI_RATE_LIMIT: str = settings.AI_RATE_LIMIT  # Mặc định "3/minute" cho endpoint AI nặng


def get_user_or_ip_key(request: Request) -> str:
    """
    Trích xuất khóa định danh cho Rate Limiter: ưu tiên user_id (sub) từ JWT Bearer Token
    để giới hạn chính xác theo từng người dùng (VD: 3 lần/phút/user), fallback về địa chỉ IP.
    """
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            try:
                payload = jwt.decode(
                    token,
                    settings.JWT_SECRET_KEY,
                    algorithms=[settings.JWT_ALGORITHM],
                    options={"require": ["exp", "sub"]},
                )
                user_id = payload.get("sub")
                if user_id:
                    return f"user:{user_id}"
            except jwt.PyJWTError:
                pass
    return f"ip:{get_remote_address(request)}"


# Khởi tạo bộ chặn Rate Limiter theo User (fallback IP) với ngưỡng mặc định
limiter = Limiter(
    key_func=get_user_or_ip_key,
    default_limits=[settings.DEFAULT_RATE_LIMIT],
    config_filename=None,  # Tránh lỗi UnicodeDecodeError trên Windows khi .env có tiếng Việt
)

# Decorator giới hạn phân tầng cho các endpoint gọi LLM nặng:
# POST /api/trips/generate, POST /api/trips/{id}/replan-feedback, POST /api/trips/{id}/resolve-conflict
ai_rate_limit = limiter.limit(AI_RATE_LIMIT, key_func=get_user_or_ip_key)
_AI_LIMIT_ITEM = parse_rate_limit(AI_RATE_LIMIT)


def require_ai_rate_limit(request: Request) -> None:
    """
    FastAPI Dependency giới hạn tần suất gọi AI (mặc định 3 lần/phút/user) cho các endpoint nặng.
    Tương thích hoàn toàn với `from __future__ import annotations` và chỉ kích hoạt khi ứng dụng
    đã gắn `app.state.limiter` (như `main.py`).
    """
    active_limiter = getattr(request.app.state, "limiter", None)
    if active_limiter is None or not getattr(active_limiter, "enabled", True):
        return

    client_key = get_user_or_ip_key(request)
    route = request.scope.get("route")
    route_key = getattr(route, "path", request.url.path)
    if not active_limiter._limiter.hit(_AI_LIMIT_ITEM, client_key, route_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn đã vượt quá giới hạn tần suất gọi AI (3 lần/phút). Vui lòng thử lại sau ít phút.",
        )


def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """Trả về lỗi HTTP 429 chuẩn tiếng Việt khi vượt ngưỡng tần suất gọi API."""
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "detail": "Bạn đã vượt quá giới hạn tần suất gọi API. Vui lòng thử lại sau ít phút."
        },
    )


def setup_security_and_cors(app: Any) -> None:
    """Gắn Middleware CORS và bộ bắt lỗi Rate Limit vào ứng dụng FastAPI chính."""
    # 1. Gắn Handler cho lỗi 429 Too Many Requests
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

    # 2. Cấu hình CORS an toàn (không bật allow_credentials nếu dùng wildcard '*')
    allow_creds = "*" not in settings.cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=allow_creds,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
        allow_headers=["*"],
    )


# ==============================================================================
# 4. PHÂN QUYỀN TRUY CẬP NHÓM DU LỊCH (TRIP ACCESS AUTHORIZATION)
# ==============================================================================
def check_group_member_permission(user_id: str, trip_id: str, db_session: Any) -> bool:
    """
    Kiểm tra người dùng hiện tại có phải thành viên hợp lệ trong Trip_Members của chuyến đi không.
    Ngăn chặn hoàn toàn truy cập trái phép từ user ngoài nhóm.
    """
    from app.database.queries import is_user_in_trip

    return is_user_in_trip(db=db_session, user_id=user_id, trip_id=trip_id)


def _get_verified_trip_id(request: Request, db: Session) -> str:
    """Lấy `trip_id` (hoặc `id`) từ đường dẫn và kiểm tra chuyến đi có tồn tại không."""
    from app.database.queries import trip_exists

    trip_id = request.path_params.get("trip_id") or request.path_params.get("id")
    if not trip_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Thiếu mã chuyến đi trong yêu cầu.",
        )
    if not trip_exists(db=db, trip_id=trip_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy chuyến đi.",
        )
    return trip_id


async def require_trip_member(
    request: Request,
    current_user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> str:
    """Dependency bắt buộc user hiện tại phải là thành viên chuyến đi (Owner hoặc Member)."""
    trip_id = _get_verified_trip_id(request, db)
    if not check_group_member_permission(user_id=current_user_id, trip_id=trip_id, db_session=db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền truy cập vào lịch trình của nhóm này.",
        )
    return current_user_id


async def require_trip_owner(
    request: Request,
    current_user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> str:
    """Dependency bắt buộc user hiện tại phải là Trưởng nhóm (Owner) của chuyến đi."""
    from app.database.queries import is_user_trip_owner

    trip_id = _get_verified_trip_id(request, db)
    if not is_user_trip_owner(db=db, user_id=current_user_id, trip_id=trip_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chỉ trưởng nhóm mới có quyền thực hiện thao tác này.",
        )
    return current_user_id
