"""BE06.2 recommendation quality (R03) tests: budget-aware ranking, clustering, diversity, zero city hardcoding."""

from __future__ import annotations

from app.modules.recommendation.reranker import shortlist_plan_places


def _place(
    pid: str,
    name: str,
    *,
    category: str = "sightseeing",
    ticket_price: float | None = 0.0,
    lat: float = 15.88,
    lng: float = 108.33,
    tags: list[str] | None = None,
    rating: float = 4.5,
    open_time: str | None = "08:00",
    close_time: str | None = "20:00",
    route_cluster: dict | None = None,
) -> dict:
    item = {
        "id": pid,
        "name": name,
        "category": category,
        "ticket_price": ticket_price,
        "latitude": lat,
        "longitude": lng,
        "tags": tags or [],
        "rating_score": rating,
        "open_time": open_time,
        "close_time": close_time,
        "is_indoor": True,
        "verification_status": "verified",
    }
    if route_cluster is not None:
        item["route_cluster"] = route_cluster
    return item


def test_r03_budget_aware_ranking_and_required_preservation():
    """Tight remaining budget prioritizes affordable/free stops while preserving mandatory places."""
    places = [
        _place("expensive_1", "Show Đắt Tiền", ticket_price=500_000, rating=4.9, tags=["văn hóa"]),
        _place("expensive_req", "Điểm Bắt Buộc", ticket_price=400_000, rating=4.2, tags=["văn hóa"]),
        _place("free_1", "Chùa Cổ Hội An", ticket_price=0, rating=4.6, tags=["văn hóa"]),
        _place("cheap_1", "Bảo Tàng Địa Phương", ticket_price=40_000, rating=4.5, tags=["văn hóa"]),
    ]
    ctx = {
        "destination_city": "Hội An",
        "party_size": 4,
        "travel_styles": ["Văn hóa"],
        "activity_budget_vnd": {"remaining_max_vnd": 600_000.0},
        "places": places,
    }
    result = shortlist_plan_places(ctx, {p["id"] for p in places}, {"expensive_req"}, days=2, windows=None)
    ids = [p["id"] for p in result]
    # Required place stays first even if expensive; affordable/free stops rank ahead of non-required over-budget stop
    assert ids[0] == "expensive_req"
    assert ids.index("free_1") < ids.index("expensive_1")
    assert ids.index("cheap_1") < ids.index("expensive_1")
    # Group cost annotations reflect party_size=4
    by_id = {p["id"]: p for p in result}
    assert by_id["cheap_1"]["estimated_group_cost_min_vnd"] == 160_000.0
    assert by_id["free_1"]["estimated_group_cost_min_vnd"] == 0.0


def test_r03_location_anchor_clustering_route_cluster_and_category_diversity():
    """Location anchor prefers nearby stops, preserves DB route_cluster metadata, and ensures food/cafe diversity."""
    places = [
        _place(f"far_sight_{i}", f"Điểm Xa {i}", lat=16.40 + i * 0.01, lng=108.90, rating=4.7)
        for i in range(15)
    ] + [
        _place(
            "near_sight",
            "Phố Cổ Gần Khách Sạn",
            lat=15.8805,
            lng=108.3305,
            rating=4.7,
            route_cluster={"cluster_id": "cluster_old_town", "name": "Old Town Core", "cardinal_direction": "Trung tâm"},
        ),
        _place("food_1", "Cơm Gà Phố Cổ", category="Ẩm thực", lat=15.881, lng=108.331, rating=4.4),
        _place("cafe_1", "Cà Phê Ven Sông", category="Cà phê", lat=15.882, lng=108.332, rating=4.3),
        _place("lodging_extra", "Homestay Phụ", category="homestay", lat=15.8801, lng=108.3301, rating=4.9),
        _place("bad_clock", "Điểm Lỗi Giờ", open_time="00:00", close_time="00:00", lat=15.8802, lng=108.3302, rating=4.4),
    ]
    ctx = {
        "destination_city": "Hội An",
        "party_size": 2,
        "location_anchor": {"latitude": 15.88, "longitude": 108.33},
        "places": places,
    }
    result = shortlist_plan_places(ctx, {p["id"] for p in places}, set(), days=2, windows=None)
    by_id = {p["id"]: p for p in result}
    ids = [p["id"] for p in result]
    assert "near_sight" in by_id
    assert by_id["near_sight"]["route_cluster"]["cluster_id"] == "cluster_old_town"
    # Food & cafe diversity guaranteed in bounded shortlist
    assert "food_1" in by_id
    assert "cafe_1" in by_id
    # Near sightseeing ranks before far sightseeing of equal rating
    assert ids.index("near_sight") < ids.index("far_sight_0")
    # Non-required lodging is deprioritized below sightseeing
    if "lodging_extra" in ids:
        assert ids.index("near_sight") < ids.index("lodging_extra")
    # PR #37 Category 2 strict open_time == close_time ("00:00"/"00:00") becomes None (unknown, never fabricated)
    if "bad_clock" in by_id:
        assert by_id["bad_clock"]["open_time"] is None
        assert by_id["bad_clock"]["close_time"] is None
