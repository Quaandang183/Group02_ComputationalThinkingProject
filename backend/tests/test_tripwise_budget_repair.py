"""Offline regression for TripWise R1. Place in backend/tests/ alongside test_planner_recovery_regressions.py."""
import json
from datetime import date, timedelta

import pytest

from app.database.models import Place
from tests.test_planner_recovery_regressions import (
    _create_user, _gemini_payload_response, _mock_offline_providers,
)


@pytest.mark.parametrize("days, party, budget, price", [
    (2, 1, 300000, 310000),
    (3, 2, 500000, 260000),
    (4, 3, 800000, 270000),
    (2, 1, 400000, 400001),
    (3, 2, 600000, 300001),
    (4, 3, 900000, 300001),
    (2, 1, 500000, 495000),  # Only the combined cost exceeds the cap.
])
def test_repair_budget_only(client, db_session, monkeypatch, days, party, budget, price):
    """Only price invalidates the proposed stops. No lodging or transport is required."""
    _, headers = _create_user(db_session, "budget-repair@example.com")
    prices = {"premium": price, **{f"low{i}": 10000 for i in range(days+2)}}
    for i, (pid, ticket) in enumerate(prices.items()):
        db_session.add(Place(
            id=pid, name=f"Bảo tàng {i}", category="Văn hóa", city="Đà Lạt",
            latitude=11.94 + i * 0.001, longitude=108.44,
            open_time="08:00", close_time="18:00", ticket_price=ticket,
            avg_duration_mins=60, rating_score=4.5, verification_status="verified",
        ))
    db_session.commit()
    draft = ["premium"] + [f"low{i}" for i in range(days-1)]
    assert sum(prices[p] for p in draft) * party > budget
    assert days * 10000 * party <= budget

    def reply(req):
        prompt = json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        assert set(draft) <= {p["id"] for p in prompt["places"]}
        return _gemini_payload_response({
            "status": "draft", "failure": None,
            "plan": {"days": [
                {"day_number": d, "stops": [{"place_id": pid, "start_time": "09:00",
                 "end_time": "10:00", "ai_reason": "Tham quan bảo tàng."}]}
                for d, pid in enumerate(draft, 1)
            ]},
        })

    counters = _mock_offline_providers(monkeypatch, gemini_handler=reply)
    start = date.today() + timedelta(days=30)
    resp = client.post("/api/v1/trips/generate", headers=headers, json={
        "destination": "Đà Lạt", "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=days-1)).isoformat(),
        "num_people": party, "budget": budget, "accommodation_required": False,
        "preferences": ["Văn hóa"],
    })
    assert resp.status_code == 201
    body = resp.json()
    diag = body["generation_diagnostics"]
    assert diag["fallback_reason_code"] == "EXCEEDS_ACTIVITY_BUDGET"
    assert counters["gemini"] == 1
    assert len(body["days"]) == days and all(day["items"] for day in body["days"])
    ids = [it["place_id"] for day in body["days"] for it in day["items"]]
    assert "premium" not in ids and len(ids) == len(set(ids))
    assert sum(prices[pid] for pid in ids) * party <= budget
