"""BE06.2 Weather & Replanning (R05) HTTP tests: T11, T12, T13, T16, provider failure, budget & lodging guards."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import httpx
from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, User
from app.modules.planning import planning_service

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _create_user(db_session, email: str, name: str) -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=name, hashed_password=get_password_hash("Pass12345!"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _seed_replan_places(db_session) -> dict[str, Place]:
    rows = [
        Place(
            id="out_park",
            name="Công viên Hoa Ngoài Trời",
            city="Đà Lạt",
            category="Thiên nhiên",
            latitude=11.948,
            longitude=108.448,
            open_time="07:00",
            close_time="18:00",
            avg_duration_mins=90,
            ticket_price=50_000.0,
            is_indoor=False,
            rating_score=4.6,
            verification_status="verified",
        ),
        Place(
            id="in_museum",
            name="Bảo tàng Trong Nhà",
            city="Đà Lạt",
            category="Văn hóa",
            latitude=11.949,
            longitude=108.449,
            open_time="08:00",
            close_time="17:00",
            avg_duration_mins=90,
            ticket_price=40_000.0,
            is_indoor=True,
            rating_score=4.7,
            verification_status="verified",
        ),
        Place(
            id="in_expensive",
            name="Khu Triển Lãm VIP",
            city="Đà Lạt",
            category="Văn hóa",
            latitude=11.9485,
            longitude=108.4485,
            open_time="08:00",
            close_time="17:00",
            avg_duration_mins=90,
            ticket_price=900_000.0,
            is_indoor=True,
            rating_score=4.9,
            verification_status="verified",
        ),
        Place(
            id="in_homestay",
            name="Homestay Trong Nhà Gần Nhất",
            city="Đà Lạt",
            category="homestay",
            latitude=11.9481,
            longitude=108.4481,
            open_time="00:00",
            close_time="23:59",
            avg_duration_mins=60,
            ticket_price=0.0,
            is_indoor=True,
            rating_score=5.0,
            verification_status="verified",
        ),
        Place(
            id="in_afternoon",
            name="Quán Cà Phê Ấm Cúng",
            city="Đà Lạt",
            category="Cà phê",
            latitude=11.950,
            longitude=108.450,
            open_time="08:00",
            close_time="21:00",
            avg_duration_mins=60,
            ticket_price=0.0,
            is_indoor=True,
            rating_score=4.5,
            verification_status="verified",
        ),
    ]
    for row in rows:
        db_session.add(row)
    db_session.commit()
    return {r.id: r for r in rows}


def _mock_gemini_draft(monkeypatch, days_payload: list[dict]):
    monkeypatch.setattr(planning_service.settings, "GEMINI_API_KEY", "mock-key")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {"status": "draft", "failure": None, "plan": {"days": days_payload}},
                                        ensure_ascii=False,
                                    )
                                }
                            ]
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        planning_service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs),
    )


def _mock_route_and_weather(monkeypatch, *, rain: float | None = 10.0, weather_error: bool = False):
    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 1.5,
            "duration_mins": 8,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        if weather_error:
            raise httpx.ReadTimeout("mock OpenWeather timeout")
        out = []
        cur = start_d
        while cur <= end_d:
            out.append(
                {
                    "date": cur.isoformat(),
                    "available": True,
                    "rain_probability_percent": rain,
                    "min_temperature_c": 16.0,
                    "max_temperature_c": 24.0,
                    "summary": "Mưa lớn" if (rain or 0) >= 70 else "Trời đẹp",
                }
            )
            cur += timedelta(days=1)
        return out

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)


def test_t11_t12_t13_rain_smart_notice_preview_readonly_and_stale_revision(client, db_session, monkeypatch):
    """T11: Rain indoor replacement (skips homestay & over-budget VIP); T12: preview read-only & blocks completed; T13: stale revision 409."""
    _seed_replan_places(db_session)
    owner, owner_h = _create_user(db_session, "replan_owner@example.com", "Chủ Replan")
    _, member_h = _create_user(db_session, "replan_member@example.com", "Thành Viên Replan")

    trip_day = date(2027, 4, 15)
    _mock_route_and_weather(monkeypatch, rain=10.0)
    _mock_gemini_draft(
        monkeypatch,
        [
            {
                "day_number": 1,
                "stops": [
                    {"place_id": "out_park", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Công viên sáng."},
                    {"place_id": "in_afternoon", "start_time": "14:00", "end_time": "15:00", "ai_reason": "Cà phê chiều."},
                ],
            }
        ],
    )

    gen = client.post(
        "/api/v1/trips/generate",
        json={
            "title": "Replan Test",
            "destination": "Đà Lạt",
            "start_date": trip_day.isoformat(),
            "end_date": trip_day.isoformat(),
            "budget": 1_500_000,
            "num_people": 2,
            "transportation": [
                {
                    "transport_id": "bus_out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "provider_name": "Nhà xe X",
                    "departure_at": "2027-04-15T05:00:00+07:00",
                    "arrival_at": "2027-04-15T07:00:00+07:00",
                    "passenger_count": 2,
                    "price_per_person": 300_000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
        headers=owner_h,
    )
    assert gen.status_code == 201, gen.text
    tid = gen.json()["trip_id"]
    rev1 = gen.json()["revision"]

    # Add custom checklist item before apply (bumps revision to rev1 + 1)
    cl_res = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={
            "expected_revision": rev1,
            "checklist": [
                *gen.json()["checklist"],
                {"checklist_id": "chk_custom_replan", "label": "Ô che mưa cá nhân", "category": "Tự thêm", "checked": True, "is_custom": True},
            ],
        },
        headers=owner_h,
    )
    assert cl_res.status_code == 200
    rev2 = cl_res.json()["revision"]
    assert rev2 > rev1

    # T13-a: POST /apply with STALE expected_revision (rev1) is REJECTED with 409 CONCURRENT_MODIFICATION!
    stale_apply = client.post(
        f"/api/v1/trips/{tid}/apply",
        json={"expected_revision": rev1},
        headers=owner_h,
    )
    assert stale_apply.status_code == 409, stale_apply.text
    assert stale_apply.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    assert client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()["status"] == "DRAFT"

    # Apply with current revision succeeds
    ok_apply = client.post(
        f"/api/v1/trips/{tid}/apply",
        json={"expected_revision": rev2},
        headers=owner_h,
    )
    assert ok_apply.status_code == 200, ok_apply.text
    active_trip = ok_apply.json()
    rev_active = active_trip["revision"]

    # Invite member & add expense to verify ledger preservation
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=owner_h).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=member_h).status_code == 200
    assert client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Tiền vé xe", "amount": 600_000, "category": "transport", "split_type": "EQUAL"},
        headers=owner_h,
    ).status_code == 201
    ledger_before = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()

    # T12: Preview replanning (ReplanFeedbackRequest) MUST NOT write to DB!
    before_items = [(i["item_id"], i["place_id"]) for i in active_trip["days"][0]["items"]]
    preview_res = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={
            "plan": {
                "party_size": 2,
                "days": [
                    {
                        "day_number": 1,
                        "stops": [
                            {"place_id": "out_park", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Công viên sáng."},
                            {"place_id": "in_afternoon", "start_time": "14:00", "end_time": "15:00", "ai_reason": "Cà phê chiều."},
                        ],
                    }
                ],
            },
            "day_number": 1,
            "stop_index": 0,
            "rejected_place_id": "out_park",
            "feedback_reason": "Trời mưa ngoài trời",
        },
        headers=owner_h,
    )
    assert preview_res.status_code == 200, preview_res.text
    preview_data = preview_res.json()
    assert preview_data["status"] == "DRAFT"
    # Must choose in_museum (40k*2=80k within remaining 900k), NOT in_homestay (lodging) and NOT in_expensive (1.8M > 900k remaining!)
    assert preview_data["replacement_place_id"] == "in_museum"
    after_preview = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    assert after_preview["revision"] == rev_active
    assert [(i["item_id"], i["place_id"]) for i in after_preview["days"][0]["items"]] == before_items

    # Weather provider failure MUST NOT create fake weather notices!
    _mock_route_and_weather(monkeypatch, weather_error=True)
    err_ref = client.post(f"/api/v1/trips/{tid}/notices/refresh", headers=owner_h)
    assert err_ref.status_code == 200, err_ref.text
    assert err_ref.json()["weather_days_available"] == 0
    assert err_ref.json()["created"] == 0

    # T11: Rain 90% triggers Smart Notice suggesting verified indoor museum (never homestay or over-budget VIP)
    _mock_route_and_weather(monkeypatch, rain=90.0)
    ref = client.post(f"/api/v1/trips/{tid}/notices/refresh", headers=owner_h)
    assert ref.status_code == 200, ref.text
    assert ref.json()["created"] >= 1

    notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=owner_h).json()["notifications"]
    rain_n = next(n for n in notifs if n["type"] == "WEATHER_ALERT")
    assert rain_n["action_required"] is True
    assert rain_n["conflict_payload"]["suggested_place"]["place_id"] == "in_museum"
    target_item_id = rain_n["conflict_payload"]["item_id"]

    # T13-b: resolve-conflict with STALE expected_revision is REJECTED with 409!
    stale_resolve = client.post(
        f"/api/v1/trips/{tid}/resolve-conflict",
        json={
            "notification_id": int(rain_n["notification_id"]),
            "item_id": target_item_id,
            "accept_alternative": True,
            "expected_revision": rev1,
        },
        headers=owner_h,
    )
    assert stale_resolve.status_code == 409, stale_resolve.text
    assert stale_resolve.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    # Accept replacement with current revision -> replaces ONLY out_park, preserves in_afternoon, CONFIRMED booking, checklist, ledger!
    ok_resolve = client.post(
        f"/api/v1/trips/{tid}/resolve-conflict",
        json={
            "notification_id": int(rain_n["notification_id"]),
            "item_id": target_item_id,
            "accept_alternative": True,
            "expected_revision": rev_active,
        },
        headers=owner_h,
    )
    assert ok_resolve.status_code == 200, ok_resolve.text
    updated = ok_resolve.json()["updated_trip"]
    assert [i["place_id"] for i in updated["days"][0]["items"]] == ["in_museum", "in_afternoon"]
    assert updated["logistics"]["transportation"][0]["booking_status"] == "CONFIRMED"
    assert any(c["checklist_id"] == "chk_custom_replan" and c["checked"] is True for c in updated["checklist"])
    ledger_after = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()
    assert ledger_after["ledger_version"] == ledger_before["ledger_version"]
    assert ledger_after["expenses"] == ledger_before["expenses"]

    # T12-b: Mark stop COMPLETED -> preview replanning on COMPLETED stop MUST be rejected with 409!
    db_row = db_session.get(Itinerary, target_item_id)
    db_row.status = "COMPLETED"
    db_session.commit()
    blocked_completed = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={
            "plan": {
                "party_size": 2,
                "days": [
                    {
                        "day_number": 1,
                        "stops": [
                            {"place_id": "in_museum", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Đã hoàn thành."},
                            {"place_id": "in_afternoon", "start_time": "14:00", "end_time": "15:00", "ai_reason": "Cà phê chiều."},
                        ],
                    }
                ],
            },
            "day_number": 1,
            "stop_index": 0,
            "rejected_place_id": "in_museum",
            "feedback_reason": "Muốn đổi chỗ khác",
        },
        headers=owner_h,
    )
    assert blocked_completed.status_code == 409, blocked_completed.text

    # A reordered preview must not offer to replace a completed stop.
    moved = json.loads(blocked_completed.request.content)
    stops = moved["plan"]["days"][0]["stops"]
    stops[0]["place_id"], stops[1]["place_id"] = stops[1]["place_id"], stops[0]["place_id"]
    moved["stop_index"] = 1
    moved_res = client.post(f"/api/v1/trips/{tid}/replan-feedback", json=moved, headers=owner_h)
    assert moved_res.status_code == 409, moved_res.text


def test_t16_no_feasible_replacement_returns_honest_response_without_mutation(client, db_session, monkeypatch):
    """T16: When no verified indoor/affordable alternative exists, return honest no_replacement and never mutate itinerary."""
    # Seed ONLY outdoor place + homestay (not a sightseeing replacement) + closed indoor place
    db_session.add_all(
        [
            Place(
                id="only_outdoor",
                name="Đồi Gió Ngoài Trời",
                city="Đà Lạt",
                category="Thiên nhiên",
                latitude=11.94,
                longitude=108.44,
                open_time="07:00",
                close_time="18:00",
                ticket_price=0.0,
                is_indoor=False,
                verification_status="verified",
            ),
            Place(
                id="closed_indoor",
                name="Nhà Trưng Bày Đóng Sáng",
                city="Đà Lạt",
                category="Văn hóa",
                latitude=11.941,
                longitude=108.441,
                open_time="18:00",
                close_time="21:00",
                ticket_price=0.0,
                is_indoor=True,
                verification_status="verified",
            ),
        ]
    )
    db_session.commit()
    _, owner_h = _create_user(db_session, "t16_owner@example.com", "Chủ T16")

    trip_day = date(2027, 4, 20)
    _mock_route_and_weather(monkeypatch, rain=10.0)
    _mock_gemini_draft(
        monkeypatch,
        [
            {
                "day_number": 1,
                "stops": [
                    {"place_id": "only_outdoor", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngắm cảnh."},
                ],
            }
        ],
    )
    gen = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": trip_day.isoformat(),
            "end_date": trip_day.isoformat(),
            "budget": 1_000_000,
            "num_people": 2,
        },
        headers=owner_h,
    )
    assert gen.status_code == 201, gen.text
    tid = gen.json()["trip_id"]
    assert client.post(f"/api/v1/trips/{tid}/apply", json={}, headers=owner_h).status_code == 200

    # Preview replanning on rain -> no_replacement!
    preview = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={
            "plan": {
                "party_size": 2,
                "days": [
                    {
                        "day_number": 1,
                        "stops": [
                            {"place_id": "only_outdoor", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngắm cảnh."},
                        ],
                    }
                ],
            },
            "day_number": 1,
            "stop_index": 0,
            "rejected_place_id": "only_outdoor",
            "feedback_reason": "Trời mưa ngoài trời",
        },
        headers=owner_h,
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["status"] == "no_replacement"

    # Replaying an old preview should fail before requesting any provider.
    stale = json.loads(preview.request.content)
    stale["plan"]["expected_revision"] = 999999
    stale_res = client.post(f"/api/v1/trips/{tid}/replan-feedback", json=stale, headers=owner_h)
    assert stale_res.status_code == 409, stale_res.text
    assert stale_res.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    # Smart Notice on 90% rain creates unverified alert without fabricating replacement or changing itinerary
    _mock_route_and_weather(monkeypatch, rain=90.0)
    ref = client.post(f"/api/v1/trips/{tid}/notices/refresh", headers=owner_h)
    assert ref.status_code == 200
    notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=owner_h).json()["notifications"]
    assert len(notifs) == 1
    assert notifs[0]["action_required"] is False
    assert "chưa xác minh được điểm thay thế" in notifs[0]["message"]
    assert client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()["days"][0]["items"][0]["place_id"] == "only_outdoor"

def test_revision_consistency_and_strict_type():
    import pytest
    from pydantic import ValidationError
    from app.modules.planning.json_schemas import EmptyApply, GenerateTripRequest
    for schema in (GenerateTripRequest, EmptyApply):
        for kwargs in ({}, {"expected_revision": None}, {"expected_revision": 3}):
            obj = schema(**kwargs)
            assert obj.model_dump() == json.loads(obj.model_dump_json())
            assert ("expected_revision" in obj.model_dump()) == bool(kwargs)
        for invalid in (True, "1", 1.0, 0):
            with pytest.raises(ValidationError):
                schema(expected_revision=invalid)
