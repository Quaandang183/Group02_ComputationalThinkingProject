"""
TRIPWISE - Core System Configuration (config.py)
Tự động nạp và kiểm tra tính hợp lệ của các biến môi trường từ .env.
Đảm bảo an toàn, không bao giờ để lộ API Key nhạy cảm.
"""

from pathlib import Path
from typing import Dict, List
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BACKEND_DIR / ".env"

DEFAULT_DEV_JWT_SECRET = "default_insecure_secret_key_change_in_production"
DEFAULT_DEV_DATABASE_URL = "sqlite:///./tripwise_dalat.db"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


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
            "using_default_jwt_secret": self.JWT_SECRET_KEY == DEFAULT_DEV_JWT_SECRET,
        }

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE_PATH),
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()
