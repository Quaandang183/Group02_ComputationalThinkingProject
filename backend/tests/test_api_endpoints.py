"""Integration test for preview draft generation and replan-feedback flow (isolated SQLite + mocked APIs)."""
from __future__ import annotations

from datetime import timedelta

from app.api import trip_routes as trips
from app.database.models import Place
from app.modules.planning.prompts import PlanDraft, PlanningResponse


def test_preview_and_replan_feedback_flow(client, db_session, monkeypatch):
    """
    Luồng 2: Tạo lịch trình đề xuất (Preview/DRAFT)
    -> Gửi phản hồi chê các mục khách sạn + ẩm thực
    -> Xác nhận bản DRAFT mới thay đổi đúng các mục bị phàn nàn và giữ nguyên điểm tham quan đã ưng ý.
    """
    # Seed verified catalog places for Đà Lạt (hotels, food, attractions).
    seed_places = [
        Place(id="h1", name="Khách sạn Trung Tâm", city="Đà Lạt", category="hotel", address="Đà Lạt", latitude=11.940, longitude=108.440, open_time="07:00", close_time="22:00", ticket_price=300000, is_indoor=True, verification_status="verified", rating_score=4.5),
        Place(id="h2", name="Homestay Rừng Thông", city="Đà Lạt", category="hotel", address="Đà Lạt", latitude=11.945, longitude=108.445, open_time="07:00", close_time="22:00", ticket_price=250000, is_indoor=True, verification_status="verified", rating_score=4.8),
        Place(id="f1", name="Quán Ăn Đông Khách", city="Đà Lạt", category="food", address="Đà Lạt", latitude=11.941, longitude=108.441, open_time="07:00", close_time="21:30", ticket_price=120000, is_indoor=True, verification_status="verified", rating_score=4.3),
        Place(id="f2", name="Bếp Củi Yên Tĩnh", city="Đà Lạt", category="food", address="Đà Lạt", latitude=11.946, longitude=108.446, open_time="07:00", close_time="21:30", ticket_price=90000, is_indoor=True, verification_status="verified", rating_score=4.7),
        Place(id="a1", name="Dinh III Bảo Đại", city="Đà Lạt", category="culture", address="Đà Lạt", latitude=11.930, longitude=108.429, open_time="07:30", close_time="17:30", ticket_price=40000, is_indoor=True, verification_status="verified", rating_score=4.6),
    ]
    db_session.add_all(seed_places)
    db_session.commit()

    # Register & authenticate via real /api/v1/auth/register endpoint.
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "traveler@example.com", "password": "Password123!", "full_name": "Linh Nguyễn"},
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    auth_headers = {"Authorization": f"Bearer {token}"}

    async def fake_forecast(lat, lng, start, end):
        return [
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "available": True,
                "rain_probability_percent": 15.0,
                "min_temperature_c": 16.0,
                "max_temperature_c": 24.0,
                "summary": "nắng nhẹ",
            }
            for i in range((end - start).days + 1)
        ]

    async def fake_route(origin, destination, mode="driving"):
        return {
            "distance_km": 2.0,
            "duration_mins": 8,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_gemini(context, *, allowed_place_ids, expected_days, required_place_ids=None, excluded_place_ids=None):
        excluded = set(excluded_place_ids or ())
        hotel = "h2" if "h1" in excluded else "h1"
        food = "f2" if "f1" in excluded else "f1"
        stops = [
            {"place_id": hotel, "start_time": "08:30", "end_time": "10:00", "ai_reason": "Nhận phòng lưu trú."},
            {"place_id": food, "start_time": "11:00", "end_time": "12:30", "ai_reason": "Dùng bữa trưa địa phương."},
            {"place_id": "a1", "start_time": "14:00", "end_time": "16:00", "ai_reason": "Tham quan di sản văn hóa."},
        ]
        plan = PlanDraft.model_validate({
            "days": [{"day_number": i + 1, "stops": stops} for i in range(expected_days)]
        })
        return PlanningResponse(status="draft", plan=plan, failure=None)

    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "get_route", fake_route)
    monkeypatch.setattr(trips, "generate_plan", fake_gemini)

    # BƯỚC 1: Tạo lịch trình đề xuất ban đầu (Preview/DRAFT)
    generate_payload = {
        "destination": "Đà Lạt",
        "start_date": "2026-12-20",
        "end_date": "2026-12-20",
        "budget": 5000000,
        "num_people": 2,
        "travel_style": ["chill", "food", "check-in"],
        "preferences": [],
        "notes": "",
    }
    gen_res = client.post("/api/v1/trips/generate", json=generate_payload, headers=auth_headers)
    assert gen_res.status_code == 201, gen_res.text

    trip_data = gen_res.json()
    trip_id = trip_data["trip_id"]
    assert trip_data["status"] == "DRAFT"
    items = [item for day in trip_data["days"] for item in day["items"]]
    assert len(items) == 3

    initial_hotels = {i["place_id"] for i in items if i["category"] == "accommodation"}
    initial_foods = {i["place_id"] for i in items if i["category"] == "food"}
    initial_attractions = {i["place_id"] for i in items if i["category"] == "culture"}
    rejected_item_ids = [i["item_id"] for i in items if i["category"] in {"accommodation", "food"}]

    # BƯỚC 2: Gửi phản hồi chê nhiều lĩnh vực (Khách sạn + Ẩm thực)
    replan_payload = {
        "selected_reasons": ["Quá đông đúc", "Chi phí cao"],
        "custom_feedback": "Khách sạn không đủ rộng, quán ăn quá đông",
        "rejected_item_ids": rejected_item_ids,
    }
    replan_res = client.post(
        f"/api/v1/trips/{trip_id}/replan-feedback",
        json=replan_payload,
        headers=auth_headers,
    )
    assert replan_res.status_code == 200, replan_res.text

    new_trip_data = replan_res.json()
    assert new_trip_data["trip_id"] == trip_id
    assert new_trip_data["status"] == "DRAFT"
    new_items = [item for day in new_trip_data["days"] for item in day["items"]]

    new_hotels = {i["place_id"] for i in new_items if i["category"] == "accommodation"}
    new_foods = {i["place_id"] for i in new_items if i["category"] == "food"}
    new_attractions = {i["place_id"] for i in new_items if i["category"] == "culture"}

    # BƯỚC 3: Xác nhận mục bị chê đã được thay mới và điểm ưng ý được giữ nguyên
    assert new_hotels.isdisjoint(initial_hotels), "Khách sạn bị chê chưa được thay thế!"
    assert new_foods.isdisjoint(initial_foods), "Quán ăn bị chê chưa được thay thế!"
    assert new_attractions == initial_attractions, "Các điểm đã ưng ý không nên bị thay đổi!"
