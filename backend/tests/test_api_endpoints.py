import pytest
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_preview_and_replan_feedback_flow(auth_headers):
    """
    Luồng 2: Tạo lịch trình đề xuất (Preview/DRAFT)
    -> Bấm 'Tạo kế hoạch khác' với nhiều lĩnh vực & lý do chê
    -> Xác nhận bản DRAFT mới thay đổi đúng các mục bị phàn nàn và giữ nguyên mục đã ưng ý.
    """
    # BƯỚC 1: Tạo lịch trình đề xuất ban đầu (Preview)
    generate_payload = {
        "destination_city": "Đà Lạt",
        "start_date": "2026-12-20",
        "end_date": "2026-12-22",
        "total_budget": 5000000,
        "num_people": 4,
        "travel_styles": ["chill", "food", "check-in"],
    }
    gen_res = client.post("/api/trips/generate", json=generate_payload, headers=auth_headers)
    assert gen_res.status_code == 200

    trip_data = gen_res.json()
    trip_id = trip_data["id"]
    assert trip_data["status"] == "DRAFT"
    assert len(trip_data["itineraries"]) > 0

    # Ghi nhận các địa điểm ban đầu theo category để đối chiếu sau khi replan
    initial_hotels = {
        item["place_id"] for item in trip_data["itineraries"] if item["category"] == "hotel"
    }
    initial_foods = {
        item["place_id"] for item in trip_data["itineraries"] if item["category"] == "food"
    }
    initial_attractions = {
        item["place_id"] for item in trip_data["itineraries"] if item["category"] == "attraction"
    }

    # BƯỚC 2: Gửi phản hồi chê nhiều lĩnh vực (Khách sạn + Ẩm thực)
    replan_payload = {
        "categories": ["hotel", "food"],
        "reasons": [
            "Khách sạn không đủ rộng",
            "Quán ăn quá đông và giá cao",
        ],
        "excluded_place_ids": list(initial_hotels | initial_foods),
    }
    replan_res = client.post(
        f"/api/trips/{trip_id}/replan-feedback",
        json=replan_payload,
        headers=auth_headers,
    )
    assert replan_res.status_code == 200

    new_trip_data = replan_res.json()
    assert new_trip_data["id"] == trip_id
    assert new_trip_data["status"] == "DRAFT"

    new_hotels = {
        item["place_id"] for item in new_trip_data["itineraries"] if item["category"] == "hotel"
    }
    new_foods = {
        item["place_id"] for item in new_trip_data["itineraries"] if item["category"] == "food"
    }
    new_attractions = {
        item["place_id"] for item in new_trip_data["itineraries"] if item["category"] == "attraction"
    }

    # BƯỚC 3: Xác nhận các mục bị chê đã bị loại bỏ & thay thế mới hoàn toàn
    assert new_hotels.isdisjoint(initial_hotels), "Khách sạn bị chê chưa được thay thế!"
    assert new_foods.isdisjoint(initial_foods), "Quán ăn bị chê chưa được thay thế!"

    # Xác nhận các điểm tham quan không bị chê vẫn được giữ nguyên
    assert new_attractions == initial_attractions, "Các điểm đã ưng ý không nên bị thay đổi!"