import asyncio
import json
from datetime import datetime,timezone
from pathlib import Path
import pytest
from app.api import trip_routes
from app.core.config import settings
from app.database.models import Place
from app.database.seed import map_place_record
from app.modules.planning import planning_service
from tests.test_fix01_03_regression import (_future_weekday,_make_user,_seed_two_day_trip,_mock_route_and_rain,_create_place)


@pytest.mark.parametrize("mode", ["ok","empty","slow","parallel","coffee","deadline","rejected"])
def test_cafe_from_catalog(client, db_session, monkeypatch, mode):
    start = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start)
    owner, headers = _make_user(db_session, "coffee@example.com")
    records = json.loads((Path(__file__).parents[1]/"app/database/raw_data/dalat_places_cleaned.json").read_text(encoding="utf-8"))
    places = [Place(**map_place_record(p,datetime.now(timezone.utc))) for p in records]
    puppy = next(p.id for p in places if "Puppy Farm" in p.name)
    places.extend(_create_place(i) for i in ("first", "lunch", "dinner"))
    trip = _seed_two_day_trip(db_session,owner,start,places=places,
        day_stops={1:[("first","10:00","11:00")],2:[("lunch","11:30","12:30"),(puppy,"15:15","16:15"),("dinner","18:00","19:00")]})
    path = "/api/v1/trips/"+trip.id
    snap = client.get(path,headers=headers).json()
    sent = []
    async def rank(body,**kwargs):
        sent.extend(json.loads(body["contents"][0]["parts"][0]["text"])["choices"])
        assert sent
        if mode in ("coffee", "deadline", "rejected"):
            from app.modules.planning.gemini_edit import EditRanking
            assert all(any(term in EditRanking._plain(row["name"]+" "+row["category"])
                           for term in ("cafe","coffee","ca phe","caphe")) for row in sent)
        else:
            assert all(row["indoor"] is True for row in sent)
        return json.dumps({"picks":[] if mode=="empty" else [{"index":0,"reason":"Có chỗ ngồi trong nhà."}]})
    monkeypatch.setattr(settings,"GEMINI_API_KEY","dummy")
    monkeypatch.setattr(planning_service,"_request_draft",rank)
    if mode in ("slow","parallel"):
        original = trip_routes.get_route
        async def route(a,b,mode_name):
            if mode=="slow" or b==first_location[0]:
                await asyncio.sleep(15)
            return await original(a,b,mode_name)
        first_location=[None]
        async def rank_with_location(body,**kw):
            answer = await rank(body,**kw)
            p=next(p for p in places if p.name==sent[0]["name"])
            first_location[0]=(p.latitude,p.longitude)
            return answer
        monkeypatch.setattr(planning_service,"_request_draft",rank_with_location)
        monkeypatch.setattr(trip_routes,"get_route",route)
    payload = dict(day_number=2,stop_index=1,rejected_place_id=puppy,
        feedback_reason="Mình không muốn đi nông trại nữa, hãy thay bằng một quán cà phê trong nhà, phù hợp để thư giãn và chụp ảnh.",
        plan=dict(expected_revision=snap["revision"],party_size=2,days=[
            dict(day_number=d["day_number"],stops=[dict(place_id=i["place_id"],start_time=i["start_time"],end_time=i["end_time"],ai_reason="Gốc.") for i in d["items"]]) for d in snap["days"]]))
    if mode in ("coffee", "deadline", "rejected"):
        payload["feedback_reason"] = "Tôi muốn đi coffee thay vì đi nông trại"
    if mode in ("deadline","rejected"):
        original_propose = trip_routes.propose_replacement
        async def deadline(*args, **kwargs):
            original_check = kwargs["check_feasible"]
            async def check(plan):
                if mode == "deadline":
                    await asyncio.sleep(1)
                rep = await original_check(plan)
                rep.feasible = False
                rep.issues.append("Blocked")
                return rep
            kwargs["check_feasible"] = check
            if mode == "deadline":
                kwargs["verification_timeout_seconds"] = 0.05
            return await original_propose(*args, **kwargs)
        monkeypatch.setattr(trip_routes,"propose_replacement",deadline)
    res=client.post(path+"/replan-feedback",headers=headers,json=payload)
    assert res.status_code==200,res.text
    out=res.json()
    assert client.get(path,headers=headers).json()["revision"]==snap["revision"]
    assert out["preview_version"] == "R4"
    if mode=="rejected":
        assert out["considered_by_gemini"]["name"] == sent[0]["name"]
        assert not out.get("reference_name") and not out.get("replacement_place_id")
    elif mode in ("slow","deadline"):
        assert out["reason"]=="TIMEOUT"
        assert out["status"]=="no_replacement" and out["reference_name"]==sent[0]["name"]
        assert not out.get("replacement_place_id")
    else:
        if mode!="coffee":
            assert out["replacement_place"]["is_indoor"] is True
        else:
            assert out["replacement_place"]["place_name"] == sent[0]["name"]
        assert out["edit_ai"]["source"]==("GEMINI" if mode in ("ok","coffee") else "CATALOG")
    if mode == "slow":
        venue_id = out["reference_place_id"]
        assert venue_id == next(p.id for p in places if p.name == sent[0]["name"])
        async def forbidden(*args, **kwargs):
            pytest.fail("Recheck must not call Gemini")
        monkeypatch.setattr(planning_service, "_request_draft", forbidden)
        monkeypatch.setattr(trip_routes, "get_route", original)
        retry = client.post(path+"/replan-feedback", headers=headers, json={**payload, "verify_place_id":venue_id})
        assert retry.status_code == 200, retry.text
        assert retry.json()["replacement_place_id"] == venue_id
        assert retry.json()["edit_ai"]["gemini_status"] == "RECHECK"
        assert client.get(path,headers=headers).json()["revision"] == snap["revision"]
        invalid = client.post(path+"/replan-feedback", headers=headers, json={**payload, "verify_place_id":puppy})
        assert invalid.status_code == 200 and not invalid.json().get("replacement_place_id")
