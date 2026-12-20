"""Shared pytest fixtures: isolated in-memory SQLite DB and offline external APIs."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure `backend/` is importable whether pytest runs from `backend/` or repo root.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Isolate tests from any production/Supabase DATABASE_URL in backend/.env BEFORE importing app modules.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["APP_ENV"] = "development"

import main as app_main  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.security import limiter  # noqa: E402
from app.database import connection as db_connection  # noqa: E402
from app.database.connection import Base, get_db  # noqa: E402

app = app_main.app

SQLALCHEMY_TEST_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    SQLALCHEMY_TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def isolate_external_apis_and_db(monkeypatch, request):
    """Prevent every test from making live external API calls or touching production DB."""
    monkeypatch.setattr(settings, "GOOGLE_MAPS_API_KEY", "")
    monkeypatch.setattr(settings, "TOMTOM_API_KEY", "")
    # Only the explicitly approved live test may use real Gemini.
    allow_live_gemini = (
        os.getenv("TRIPWISE_GEMINI_LIVE") == "1"
        and request.node.nodeid.endswith(
            "test_planning_service.py::test_live_gemini_structured_output"
        )
    )
    if not allow_live_gemini:
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "OPENWEATHER_API_KEY", "")
    monkeypatch.setattr(app_main, "engine", engine)
    monkeypatch.setattr(db_connection, "engine", engine)
    monkeypatch.setattr(db_connection, "SessionLocal", TestingSessionLocal)
    limiter._storage.reset()


@pytest.fixture(scope="function")
def db_session():
    """Khởi tạo toàn bộ bảng ORM sạch trên RAM trước mỗi test và xóa sau khi chạy xong."""
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture(scope="function")
def client(db_session):
    """TestClient của FastAPI dùng DB ảo thay vì PostgreSQL/Supabase thật."""
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    previous_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


@pytest.fixture
def mock_maps_service():
    """Giả lập maps_service.py: khoảng cách, thời gian di chuyển và kiểm tra GPS <= 300m."""
    mock = MagicMock()
    mock.get_route_info.return_value = {
        "distance_km": 3.5,
        "travel_time_mins": 12,
        "duration_mins": 12,
        "traffic_status": "NORMAL",
        "traffic_delay_mins": 0,
        "source": "tomtom_routes",
        "verified": True,
    }
    mock.calculate_haversine_meters.return_value = 120.0
    return mock


@pytest.fixture
def mock_weather_service():
    """Giả lập weather_service.py: trả về dự báo theo ngày."""
    mock = MagicMock()
    mock.get_daily_forecast.return_value = [
        {
            "date": "2026-10-24",
            "available": True,
            "rain_probability_percent": 10.0,
            "min_temperature_c": 16.0,
            "max_temperature_c": 24.0,
            "summary": "nắng nhẹ",
        }
    ]
    return mock


@pytest.fixture
def mock_ai_llm():
    """Giả lập phản hồi JSON chuẩn từ TravelAgent LLM."""
    mock = MagicMock()
    mock.generate_itinerary.return_value = {
        "trip_title": "Đà Lạt 3N2Đ",
        "match_score": None,
        "days": [
            {
                "day_number": 1,
                "items": [
                    {
                        "place_name": "Dinh III Bảo Đại",
                        "start_time": "08:30",
                        "end_time": "10:30",
                        "estimated_cost": 40000.0,
                    }
                ],
            }
        ],
    }
    return mock
