"""Exercise the real routes with SQLite and offline API stubs."""
from datetime import timedelta
from tests.test_be052_smart_notice import _make_user, _mock_route_and_rain, _setup_active_trip, _future_weekday
from app.api import trip_routes
from app.database.models import Place, Itinerary


def test_three_days_preview_apply_and_add(client, db_session, monkeypatch):
    date = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, date)
    owner, headers = _make_user(db_session, "edit-rain@example.com")
    def place(pid, indoor, opening="07:00"):
        return Place(id=pid, name=pid, city="Đà Lạt", category="Culture", is_indoor=indoor,
                     latitude=11.94, longitude=108.441, open_time=opening, close_time="20:00",
                     verification_status="verified", ticket_price=20000.0)
    trip, first = _setup_active_trip(db_session, owner, date, [
        place("out1",False),place("out2",False),place("out3",False),place("indoor",True),
        place("add",True,"11:30"),place("a-closed",True,"14:00")], "out1")
    trip.end_date += timedelta(days=2)
    for n in [2,3]:
        db_session.add(Itinerary(trip_id=trip.id, place_id=f"out{n}",day_number=n,order_index=0,
                                 start_time="09:00",end_time="11:00",status="PENDING",estimated_cost=40000))
    db_session.commit()
    url = f"/api/v1/trips/{trip.id}"
    async def weather(*args):
        return [{"date":(date + timedelta(days=n)).isoformat(), "available":True,
                 "rain_probability_percent":80+n, "rain_samples":[{"time":"10:00","percent":80+n}]} for n in range(3)]
    monkeypatch.setattr(trip_routes, "get_daily_forecast", weather)
    def read():
        r=client.get(url,headers=headers)
        assert r.status_code==200,r.text
        return r.json()
    old=read()
    res=client.get(url+"/rain-options",headers=headers)
    assert res.status_code==200,res.text
    days=res.json()["days"]
    assert [d["options"][0]["samples"][0]["percent"] for d in days]==[80,81,82]
    assert all(d["options"][0]["alternative"]["place_id"]=="indoor" for d in days)
    assert read()["revision"]==old["revision"]
    edits=[{"day_number": d["day_number"],"items":[{k:it[k] for k in ("item_id","place_id","start_time","end_time")} for it in d["items"]]} for d in old["days"]]
    edits[1]["items"][0]["place_id"]="indoor"
    def put(revision):
        return client.put(url+"/manual-edit",headers=headers,json={"expected_revision":revision,"days":edits})
    r=put(old["revision"])
    assert r.status_code==200,r.text
    assert put(old["revision"]).status_code==409
    new=read()
    assert [d["items"][0]["place_id"] for d in new["days"]]==["out1","indoor","out3"]
    edits[1]["items"].append({"place_id":"add","start_time":"13:00","end_time":"14:00"})
    r=put(new["revision"])
    assert r.status_code==200,r.text
    assert [it["place_id"] for it in read()["days"][1]["items"]]==["indoor","add"]


def test_openweather_keeps_local_sample_times(monkeypatch):
    import asyncio
    import httpx
    from datetime import date, datetime, timezone
    from app.modules.tool_usage import weather_service as ws
    mock = httpx.MockTransport(lambda req: httpx.Response(200, json={"list": [
        {"dt": datetime(2027,3,15,18,tzinfo=timezone.utc).timestamp(), "pop":0.91},
        {"dt": datetime(2027,3,15,9,tzinfo=timezone.utc).timestamp(), "pop":0.74},
        {"dt": datetime(2027,3,15,12,tzinfo=timezone.utc).timestamp(), "pop":None}
    ]}))
    orig = httpx.AsyncClient
    monkeypatch.setattr(ws.settings, "OPENWEATHER_API_KEY", "offline")
    monkeypatch.setattr(ws.httpx, "AsyncClient", lambda **kw: orig(transport=mock, **kw))
    result = asyncio.run(ws.get_daily_forecast(11,108,date(2027,3,15),date(2027,3,16)))
    assert [d["rain_samples"] for d in result] == [
        [{"time":"16:00","percent":74.0}], [{"time":"01:00","percent":91.0}]
    ]
