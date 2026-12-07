from contextlib import asynccontextmanager
from typing import AsyncGenerator, Dict, Any
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.database.connection import Base, engine, check_db_connection

# Khởi tạo bộ giới hạn tần suất gọi API (Rate Limiter)
try:
    from app.core.security import limiter
except (ImportError, AttributeError):
    limiter = Limiter(
        key_func=get_remote_address,
        default_limits=["60/minute"],
        config_filename=None,  # Tránh lỗi UnicodeDecodeError trên Windows khi .env có tiếng Việt
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Khởi tạo các bảng Database (nếu chưa có) ngay khi Server bắt đầu chạy."""
    try:
        # Import models để SQLAlchemy nhận diện các bảng trước khi gọi create_all
        import app.database.models  # noqa: F401
    except ImportError:
        pass
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="TripWise AI TravelAgent API",
    description="Hệ thống Backend lập kế hoạch du lịch thông minh & đồng bộ nhóm cho ứng dụng TripWise.",
    version="1.0.0",
    lifespan=lifespan,
)

# 1. Gắn Rate Limiter và trình xử lý lỗi vượt quá giới hạn (HTTP 429)
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)


@app.exception_handler(RateLimitExceeded)
async def custom_rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """Trả về thông báo lỗi tiếng Việt chuẩn khi người dùng spam gọi AI quá nhanh."""
    return JSONResponse(
        status_code=429,
        content={"detail": "Bạn đang thao tác quá nhanh. Vui lòng đợi ít phút trước khi thử lại."},
    )


# 2. Cấu hình CORS Middleware cho phép Mobile App kết nối
import os

# Đọc danh sách nguồn hợp lệ từ .env của Security & DB (nếu có)
raw_origins = os.getenv("ALLOWED_ORIGINS", "*")
allowed_origins = [origin.strip() for origin in raw_origins.split(",")] if raw_origins != "*" else ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 3. Tự động nạp các Router từ thư mục app/api/ (An toàn ngay cả khi các file route đang trống)
try:
    from app.api.auth_routes import router as auth_router
    app.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])
except (ImportError, AttributeError):
    pass

try:
    from app.api.trip_routes import router as trip_router
    app.include_router(trip_router, prefix="/api/trips", tags=["Trips & AI Planning"])
except (ImportError, AttributeError):
    pass

try:
    from app.api.culture_routes import router as culture_router
    app.include_router(culture_router, prefix="/api", tags=["Culture & Smart Notice"])
except (ImportError, AttributeError):
    pass


@app.get("/", tags=["Health Check"])
def root() -> Dict[str, str]:
    """Endpoint mặc định kiểm tra Server FastAPI đã trực tuyến."""
    return {"message": "Chào mừng đến với TripWise AI Backend!"}


@app.get("/health", tags=["Health Check"])
def health_check() -> Dict[str, Any]:
    """Kiểm tra trạng thái hoạt động của Server và kết nối Database thực tế."""
    db_ok = check_db_connection()
    return {
        "status": "healthy" if db_ok else "error",
        "database_connected": db_ok,
    }