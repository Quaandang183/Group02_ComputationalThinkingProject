import json
import httpx
import pytest
from app.core.config import settings
from tests.test_fix01_03_regression import (
    _mock_route_and_rain, _future_weekday, _make_user, _create_place, _seed_two_day_trip,
    _days_payload_from_trip_json,
)


@pytest.mark.parametrize("mode,status", [
    ("ok", "RANKED"), ("missing", "NO_KEY"), ("bad", "INVALID_OUTPUT"),
    ("timeout", "TIMEOUT"), ("empty", "NO_MATCH"), ("quota", "RATE_LIMIT"),
    ("stale", None), ("duplicate", "INVALID_OUTPUT"),
])
def test_gemini_edit(client, db_session, monkeypatch, mode, status):
    start = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start)
    owner, headers = _make_user(db_session, "editor@example.com")
    trip = _seed_two_day_trip(db_session, owner, start,
        places=[_create_place("old"), _create_place("next_day"),
                _create_place("a_near", name="Cafe Near"), _create_place("not_coffee", name="Bảo tàng"), _create_place("b_cafe", name="Cafe Muse", lat=11.945),
                _create_place("closed", close_time="14:00")],
        day_stops={1: [("next_day", "09:00", "10:00")], 2: [("old", "15:15", "16:15")]})
    base = "/api/v1/trips/" + trip.id
    before = client.get(base, headers=headers).json()
    calls = []
    async def post(self, url, **kw):
        assert url.endswith(":generateContent")
        body = kw["json"]
        data = json.loads(body["contents"][0]["parts"][0]["text"])
        assert "editor@example.com" not in str(body) and trip.id not in str(body)
        assert "cà phê" in data["request"]
        assert {row["name"] for row in data["choices"]} == {"Cafe Near", "Cafe Muse"}
        calls.append(data)
        if mode == "timeout":
            raise TimeoutError()
        req = httpx.Request("POST", url)
        if mode == "quota":
            return httpx.Response(429, request=req, headers={"Retry-After": "60"})
        idx = next(p["index"] for p in data["choices"] if p["name"] == "Cafe Muse")
        pick = dict(index=999 if mode == "bad" else idx, reason="Có không gian trong nhà.")
        picks = [] if mode == "empty" else [pick] * (2 if mode == "duplicate" else 1)
        return httpx.Response(200, request=req, json={"candidates":[{"finishReason":"STOP",
            "content":{"parts":[{"text": json.dumps(dict(picks=picks))}]}}]})
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "" if mode == "missing" else "dummy")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    payload = dict(day_number=2, stop_index=0, rejected_place_id="old",
        feedback_reason="Muốn đi cà phê, editor@example.com",
        plan=dict(expected_revision=99 if mode == "stale" else before["revision"], party_size=2,
                  days=[dict(day_number=d["day_number"], stops=[dict(place_id=i["place_id"],
                     start_time=i["start_time"], end_time=i["end_time"], ai_reason="Điểm cũ.")
                     for i in d["items"]]) for d in before["days"]]))
    res = client.post(base + "/replan-feedback", json=payload, headers=headers)
    assert bool(calls) == (mode not in ("missing", "stale")), res.text
    if mode == "stale":
        assert res.status_code == 409
        return
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["edit_ai"]["gemini_status"] == status
    assert out["edit_ai"]["source"] == ("GEMINI" if mode == "ok" else "CATALOG")
    assert out["replacement_place_id"] == ("b_cafe" if mode == "ok" else "a_near")
    current = client.get(base, headers=headers).json()
    assert current["revision"] == before["revision"]
    assert current["days"][1]["items"][0]["place_id"] == "old"
    if mode == "ok":
        days = _days_payload_from_trip_json(current)
        days[1]["items"][0]["place_id"] = out["replacement_place_id"]
        saved = client.put(base + "/manual-edit", headers=headers, json=dict(days=days,expected_revision=current["revision"]))
        assert saved.status_code == 200, saved.text
        reread = client.get(base, headers=headers).json()
        assert reread["days"][1]["items"][0]["place_id"] == "b_cafe"
        assert reread["days"][0]["items"][0]["place_id"] == "next_day"
