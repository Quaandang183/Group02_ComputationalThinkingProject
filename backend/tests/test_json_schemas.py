"""Contract regression tests; no DB, network or AI keys required.

From backend: python -m pytest --noconftest tests/test_json_schemas.py -q
"""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from app.modules.planning import json_schemas as schemas
from app.modules.planning import prompts


PLACE_ID = "dalat_1d3d9a49f5"
OTHER_ID = "dalat_1aef6207b3"
CATEGORY = "Ẩm thực, Văn hóa bản địa"


def search(**changes):
    return dict(query=" Quán ăn Đà Lạt ", city="Đà Lạt", category=CATEGORY,
                preferences=["Yên tĩnh"], limit=2) | changes


def suggestion(pid=PLACE_ID):
    return dict(id=pid, name="Tiệm ăn Đà Lạt Phố", category=CATEGORY,
                reason="Phù hợp sở thích")


def stop(pid=PLACE_ID, start="08:00", end="09:00"):
    return dict(place_id=pid, start_time=start, end_time=end, ai_reason="Phù hợp sở thích")


def day(number=1, stops=None):
    return dict(day_number=number, stops=[stop()] if stops is None else stops)


def draft(days=None):
    return dict(status="draft", plan=dict(days=[day()] if days is None else days), failure=None)


@pytest.mark.parametrize("pid", [PLACE_ID, OTHER_ID, "guide_dl_007", "homestay_dalat_001", "x" * 64])
def test_valid_ids(pid):
    assert TypeAdapter(schemas.PlaceId).validate_python(pid) == pid


@pytest.mark.parametrize("pid", ["", " ", " x", "x ", "x y", "x\t1", "x\n", "x" * 65, 12])
def test_reject_invalid_ids(pid):
    with pytest.raises(ValidationError):
        TypeAdapter(schemas.PlaceId).validate_python(pid, strict=True)


def test_multilingual_category_and_trim():
    req = schemas.PlaceSearchRequest.model_validate(search())
    assert req.query == "Quán ăn Đà Lạt"
    assert req.category == CATEGORY
    assert req.limit == 2


@pytest.mark.parametrize("changes", [dict(limit=0), dict(limit=21), dict(limit="2"),
    dict(limit=True), dict(query="  "), dict(city=""), dict(preferences=["x"] * 21),
    dict(unexpected="x")])
def test_invalid_search(changes):
    with pytest.raises(ValidationError):
        schemas.PlaceSearchRequest.model_validate(search(**changes))


def test_search_required_fields_unchanged():
    spec = schemas.PlaceSearchRequest.model_json_schema()
    assert set(spec["required"]) == {"query", "city", "preferences", "limit"}
    assert spec["additionalProperties"] is False


def test_place_response_valid_and_empty():
    req = schemas.PlaceSearchRequest.model_validate(search())
    response = schemas.validate_place_response(json.dumps({"places": [suggestion()]}), req, {PLACE_ID})
    assert response.places[0].id == PLACE_ID
    assert not schemas.validate_place_response('{"places": []}', req, {PLACE_ID}).places


@pytest.mark.parametrize("places,limit,allowed", [
    ([suggestion(), suggestion()], 2, {PLACE_ID}),
    ([suggestion(), suggestion(OTHER_ID)], 1, {PLACE_ID, OTHER_ID}),
    ([suggestion(OTHER_ID)], 2, {PLACE_ID}),
])
def test_place_response_invalid(places, limit, allowed):
    req = schemas.PlaceSearchRequest.model_validate(search(limit=limit))
    with pytest.raises(ValueError):
        schemas.validate_place_response(json.dumps({"places": places}), req, allowed)


def test_bad_json():
    req = schemas.PlaceSearchRequest.model_validate(search())
    with pytest.raises(ValidationError):
        schemas.validate_place_response("not json", req, set())


@pytest.mark.parametrize("start,end", [("8:00", "09:00"), ("24:00", "24:01"),
    ("08:60", "09:00"), ("09:00", "08:00"), ("08:00", "08:00"), ("23:00", "01:00")])
def test_invalid_time(start, end):
    with pytest.raises(ValidationError):
        schemas.DraftStop.model_validate(stop(start=start, end=end))


def test_adjacent_stops_and_repeat_place_are_allowed():
    # A repeat can be a hotel/meal; do not impose an unsupported global uniqueness rule.
    model = schemas.DraftDay.model_validate(day(stops=[stop(), stop(start="09:00", end="10:00")]))
    assert len(model.stops) == 2


@pytest.mark.parametrize("stops", [[], [stop(), stop(start="08:30", end="10:00")],
    [stop(start="10:00", end="11:00"), stop()]])
def test_invalid_daily_stops(stops):
    with pytest.raises(ValidationError):
        schemas.DraftDay.model_validate(day(stops=stops))


@pytest.mark.parametrize("days", [[], [day(2)], [day(1), day(3)], [day(1), day(1)],
    [day(i) for i in range(1, 32)]])
def test_day_order_in_ai_and_api(days):
    for model in (schemas.PlanDraft, schemas.PlanSubmission):
        with pytest.raises(ValidationError):
            model.model_validate({"days": days})


def test_max_trip_days_and_submission_roundtrip():
    days = [day(i) for i in range(1, 31)]
    submission = schemas.PlanSubmission.model_validate({"days": days, "party_size": 30})
    assert submission.as_plan().model_dump() == {"days": days}


@pytest.mark.parametrize("payload", [
    dict(status="draft", plan=None, failure=None),
    dict(status="draft", plan={"days": [day()]}, failure={"reason": "x"}),
    dict(status="no_plan", plan={"days": [day()]}, failure=None),
    dict(status="no_plan", plan=None, failure=None),
    dict(status="DRAFT", plan={"days": [day()]}, failure=None),
])
def test_invalid_planning_status(payload):
    with pytest.raises(ValidationError):
        schemas.PlanningResponse.model_validate(payload)


def test_valid_no_plan_and_required_nullable_fields():
    payload = dict(status="no_plan", plan=None, failure={"reason": "Không đủ dữ liệu"})
    response = schemas.validate_planning_response(json.dumps(payload), allowed_place_ids=set(), expected_days=1)
    assert response.model_dump() == payload
    assert set(schemas.PlanningResponse.model_json_schema()["required"]) == {"status", "plan", "failure"}


@pytest.mark.parametrize("kwargs", [dict(expected_days=0), dict(expected_days=31),
    dict(expected_days=2), dict(allowed_place_ids={OTHER_ID}),
    dict(required_place_ids={OTHER_ID}), dict(excluded_place_ids={PLACE_ID})])
def test_planning_context_constraints(kwargs):
    opts = dict(allowed_place_ids={PLACE_ID, OTHER_ID}, expected_days=1) | kwargs
    with pytest.raises(ValueError):
        schemas.validate_planning_response(json.dumps(draft()), **opts)


def test_planning_context_success():
    result = schemas.validate_planning_response(json.dumps(draft()),
        allowed_place_ids={PLACE_ID}, required_place_ids={PLACE_ID}, expected_days=1)
    assert result.model_dump() == draft()


@pytest.mark.parametrize("payload", [dict(party_size=0), dict(party_size=31), dict(notes="x" * 4001),
    dict(unknown=True)])
def test_invalid_generate(payload):
    with pytest.raises(ValidationError):
        schemas.GenerateTripRequest.model_validate(payload)


def test_api_request_defaults_and_strict_party_size():
    assert schemas.GenerateTripRequest().model_dump() == {"notes": "", "party_size": 1}
    assert schemas.GenerateTripRequest.model_validate({"party_size": 2, "notes": " hi "}).model_dump() == {
        "notes": "hi", "party_size": 2}
    with pytest.raises(ValidationError):
        schemas.GenerateTripRequest.model_validate({"party_size": "2"})


def test_replan_uses_shared_types():
    data = dict(plan={"days": [day()]}, day_number=1, stop_index=0,
                rejected_place_id=PLACE_ID, feedback_reason=" Đổi quán ")
    assert schemas.ReplanFeedbackRequest.model_validate(data).feedback_reason == "Đổi quán"
    for changes in [dict(day_number=31), dict(stop_index=-1), dict(rejected_place_id="x y"),
                    dict(feedback_reason=" ")]:
        with pytest.raises(ValidationError):
            schemas.ReplanFeedbackRequest.model_validate(data | changes)


def test_old_imports_reference_same_models_and_prompt_works():
    for name in ("PlaceId", "Clock", "Reason", "DraftModel", "DraftStop", "DraftDay", "PlanDraft",
                 "NoPlan", "PlanningResponse", "validate_planning_response"):
        assert getattr(prompts, name) is getattr(schemas, name)
    messages = prompts.build_planning_messages({"city": "Đà Lạt"})
    assert json.loads(messages[0]["content"].split("JSON schema:\n", 1)[1]) == schemas.PlanningResponse.model_json_schema()
    assert prompts.format_replan_notice("rain", "A", "B")[0] == "Cảnh báo mưa"


def test_invalid_day_order_returns_422_at_http_boundary():
    app = FastAPI()

    @app.put("/manual-edit")
    def manual_edit(payload: schemas.PlanSubmission):
        return payload.as_plan().model_dump()

    client = TestClient(app)
    assert client.put("/manual-edit", json={"days": [day(2)]}).status_code == 422
    assert client.put("/manual-edit", json={"days": [day()]}).status_code == 200


def test_week34_create_trip():
    data = dict(destination="Đà Lạt", start_date="2026-12-12", end_date="2026-12-14", budget=6000000, num_people=3)
    assert schemas.CreateTripRequest.model_validate(data).num_people == 3
    with pytest.raises(ValidationError):
        schemas.CreateTripRequest.model_validate(data | {"end_date": "2026-12-11"})


@pytest.mark.parametrize("latitude,longitude", [(91, 108), (11, 181), (float("nan"), 108), ("11", 108)])
def test_week34_invalid_gps(latitude, longitude):
    with pytest.raises(ValidationError):
        schemas.CheckinRequest.model_validate(dict(latitude=latitude, longitude=longitude))


def test_week34_gps_and_invite():
    assert schemas.CheckinRequest(latitude=11.94, longitude=108.44).latitude == 11.94
    assert schemas.InviteRequest(expires_in_hours=72).expires_in_hours == 72
    assert schemas.ResolveConflictRequest(notification_id=1, item_id="item1").accept_alternative
    assert schemas.EmptyApply().model_dump() == {}


def test_week34_expenses():
    assert schemas.ExpenseRequest(title="Ăn trưa", amount=100000, participant_ids=["u1", "u2"]).split_type == "EQUAL"
    with pytest.raises(ValidationError):
        schemas.ExpenseRequest(title="Ăn trưa", amount=100000, participant_ids=["u1", "u1"])
    with pytest.raises(ValidationError):
        schemas.ExpenseRequest(title="Ăn trưa", amount=100000, split_type="CUSTOM")
    assert schemas.ExpenseRequest(title="Ăn trưa", amount=100000, split_type="CUSTOM", splits=[{"user_id": "u1", "amount": 100000}]).splits[0].user_id == "u1"


def test_week34_manual_edit_and_feedback():
    item = dict(item_id="a", place_id=PLACE_ID, start_time="08:00", end_time="09:00", name="Ignored")
    model = schemas.ManualEdit(days=[{"day_number": 1, "items": [item]}])
    assert model.as_plan().days[0].stops[0].place_id == PLACE_ID
    with pytest.raises(ValidationError):
        schemas.ManualEdit(days=[{"day_number": 1, "items": [item, item | {"start_time":"09:00", "end_time":"10:00"}]}])
    assert schemas.FrontendFeedback(selected_reasons=["Quá đông"]).selected_reasons
    with pytest.raises(ValidationError):
        schemas.FrontendFeedback()
