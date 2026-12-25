"""AI edit when the trip's cost is only partly known (An Lạc Tâm has no confirmed unit price)."""
import json
import ssl
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.api import trip_routes
from app.core.config import settings
from app.core.http_tls import shared_ssl_context
from app.database.models import Place
from app.database.seed import map_place_record
from app.modules.planning.feasibility_checker import FeasibilityReport
from app.modules.planning.gemini_edit import EditRanking
from app.modules.planning.place_cost_service import estimate_place_cost
from tests.test_fix01_03_regression import (
    _create_place, _days_payload_from_trip_json, _future_weekday, _make_user, _mock_route_and_rain, _seed_two_day_trip,
)

CATALOG = Path(__file__).parents[1] / "app/database/raw_data/dalat_places_cleaned.json"
DAY_2 = [
    ("Là Nhà Homestay", "08:00", "09:00"),
    ("An Lạc Tâm", "11:30", "12:30"),
    ("Nông Trại Cún Puppy Farm", "15:15", "16:15"),
    ("Ghiền BBQ Buffet Đà Lạt", "18:00", "19:00"),
    ("One More Cafe", "19:45", "20:45"),
]


def _is_cafe(name, category):
    text = EditRanking._plain(f"{name} {category or ''}")
    return any(term in text for term in ("cafe", "coffee", "ca phe"))


@pytest.fixture
def demo_trip(client, db_session, monkeypatch):
    """The reported day-2 itinerary on the real Đà Lạt catalog. Returns a function that asks for an edit."""
    start = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start)
    owner, headers = _make_user(db_session, "demo-edit@example.com")
    records = json.loads(CATALOG.read_text(encoding="utf-8"))
    places = [Place(**map_place_record(r, datetime.now(timezone.utc))) for r in records]
    ids = {p.name: p.id for p in places}
    by_id = {p.id: p for p in places}
    places.append(_create_place("day_one"))

    def ask(target, *, budget=5_000_000.0, feedback="Tôi muốn đi coffee"):
        trip = _seed_two_day_trip(
            db_session, owner, start, places=places, budget=budget,
            day_stops={1: [("day_one", "10:00", "11:00")], 2: [(ids[n], a, b) for n, a, b in DAY_2]},
        )
        path = "/api/v1/trips/" + trip.id
        before = client.get(path, headers=headers).json()
        stop_index = [n for n, _, _ in DAY_2].index(target)
        res = client.post(path + "/replan-feedback", headers=headers, json=dict(
            day_number=2, stop_index=stop_index, rejected_place_id=ids[target], feedback_reason=feedback,
            plan=dict(expected_revision=before["revision"], party_size=2, days=[
                dict(day_number=d["day_number"], stops=[
                    dict(place_id=i["place_id"], start_time=i["start_time"], end_time=i["end_time"], ai_reason="Gốc.")
                    for i in d["items"]]) for d in before["days"]]),
        ))
        assert res.status_code == 200, res.text
        # A preview never changes the saved itinerary.
        assert client.get(path, headers=headers).json()["revision"] == before["revision"]
        return res.json(), before, path

    ask.ids, ask.by_id, ask.headers = ids, by_id, headers
    return ask


def _gemini(monkeypatch, status):
    calls = []

    async def post(self, url, **kw):
        calls.append(url)
        request = httpx.Request("POST", url)
        if status != 200:
            return httpx.Response(status, request=request)
        picks = {"picks": [{"index": 0, "reason": "Quán cà phê đúng mong muốn."}]}
        return httpx.Response(200, request=request, json={"candidates": [{
            "finishReason": "STOP", "content": {"parts": [{"text": json.dumps(picks)}]}}]})

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "dummy")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls


@pytest.mark.parametrize("gemini_status", [200, 503])
def test_an_lac_tam_can_become_a_cafe_and_be_saved(client, demo_trip, monkeypatch, gemini_status):
    calls = _gemini(monkeypatch, gemini_status)
    old = demo_trip.by_id[demo_trip.ids["An Lạc Tâm"]]
    assert old.ticket_price is None and estimate_place_cost(old, party_size=1).known_exact is None

    out, before, path = demo_trip("An Lạc Tâm")

    assert calls
    assert out["status"] == "DRAFT", out
    new = out["replacement_place"]
    assert _is_cafe(new["place_name"], new["source_category"])
    assert new["estimated_cost"] is not None
    assert out["budget_certain"] is False
    assert out["feasibility"]["feasible"] is True

    days = _days_payload_from_trip_json(before)
    days[1]["items"][1]["place_id"] = out["replacement_place_id"]
    saved = client.put(path + "/manual-edit", headers=demo_trip.headers,
                       json=dict(days=days, expected_revision=before["revision"]))
    assert saved.status_code == 200, saved.text
    reread = client.get(path, headers=demo_trip.headers).json()
    assert [i["place_id"] for i in reread["days"][1]["items"]] == [
        out["replacement_place_id"] if n == "An Lạc Tâm" else demo_trip.ids[n] for n, _, _ in DAY_2]


def test_known_costs_still_cannot_exceed_the_budget(demo_trip):
    # The lowest possible cost of every other stop, for two people.
    others = 2 * 30_000
    for name, _, _ in DAY_2:
        cost = estimate_place_cost(demo_trip.by_id[demo_trip.ids[name]], party_size=2)
        if name != "An Lạc Tâm" and not cost.is_lodging_rate:
            others += float(cost.known_exact or cost.min_total or 0)

    out, _, _ = demo_trip("An Lạc Tâm")
    price = out["replacement_place"]["estimated_cost"]
    assert price > 0
    enough, _, _ = demo_trip("An Lạc Tâm", budget=others + 2 * price)
    assert enough["replacement_place_id"] == out["replacement_place_id"]
    short, _, _ = demo_trip("An Lạc Tâm", budget=others)
    assert short["status"] == "no_replacement" and not short.get("replacement_place_id")


def test_unverified_route_is_still_rejected(demo_trip, monkeypatch):
    async def estimated(origin, destination, mode="driving"):
        return {"distance_km": 2.4, "duration_mins": 10, "verified": False, "traffic_status": None, "source": "estimate"}

    monkeypatch.setattr(trip_routes, "get_route", estimated)
    out, _, _ = demo_trip("An Lạc Tâm")
    assert out["status"] == "no_replacement" and not out.get("replacement_place_id")


def _report(**changes):
    values = dict(
        feasible=True, verified=False, issues=[], warnings=[], estimated_cost=0.0,
        route_distance_km=0.0, route_duration_mins=0, _stop_verified={(1, 0): True},
        _route_verified={(1, 0): True}, _stop_prices={(1, 0): 50_000.0}, _cost_complete=False,
    )
    return FeasibilityReport(**{**values, **changes})


def test_missing_old_price_is_only_accepted_for_a_user_edit():
    # Automatic Smart Notice suggestions keep the strict comparison.
    assert _report().replacement_is_verified(1, 0, None) is False
    assert _report().replacement_is_verified(1, 0, None, allow_unknown_old_price=True) is True
    # The new venue still needs a clear price, and a known old price is still compared.
    assert _report(_stop_prices={}).replacement_is_verified(1, 0, None, allow_unknown_old_price=True) is False
    assert _report().replacement_is_verified(1, 0, 30_000, allow_unknown_old_price=True) is False
    assert _report(_stop_verified={(1, 0): False}).replacement_is_verified(1, 0, None, allow_unknown_old_price=True) is False
    over = _report(feasible=False, issues=["Vượt ngân sách"])
    assert over.replacement_is_verified(1, 0, None, allow_unknown_old_price=True) is False


def test_shared_tls_context_still_verifies_certificates():
    context = shared_ssl_context()
    assert context is shared_ssl_context()
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname is True
