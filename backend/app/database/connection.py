import os
from typing import Generator
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker, Session

# Nạp biến môi trường từ file .env (hoặc dùng fallback nếu Security & DB chưa xong config.py)
load_dotenv()

try:
    from app.core.config import settings
    DATABASE_URL: str = settings.DATABASE_URL
except (ImportError, AttributeError):
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./tripwise_dev.db")

# Phân loại cấu hình Engine dựa trên loại Database (SQLite vs PostgreSQL)
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
else:
    engine = create_engine(
        DATABASE_URL,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        pool_recycle=1800,
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Class cơ sở để file database/models.py kế thừa tạo 10 bảng ORM
Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """Cung cấp Database Session cho mỗi API request và tự động đóng kết nối khi hoàn tất."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_db_connection() -> bool:
    """Kiểm tra kết nối tới Database có hoạt động bình thường hay không."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False