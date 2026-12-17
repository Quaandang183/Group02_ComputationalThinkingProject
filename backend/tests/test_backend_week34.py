"""Isolated Week 3/4 acceptance tests: SQLite + TestClient, external APIs mocked.

Run from backend/: python -m pytest --noconftest tests/test_backend_week34.py -q
The fixture overrides authentication rather than testing real JWT/password hashing.
"""
from __future__ import annotations
from datetime import datetime,date,timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI,Depends,Header,HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,event
from sqlalchemy.orm import sessionmaker,Session
from sqlalchemy.pool import StaticPool

from app.api import trip_routes as trips
from app.api.culture_routes import router as culture_router
from app.api.dependencies import get_current_user
from app.database.connection import Base,get_db
from app.database.models import User,Place,ActivityCheckin,Trip,Itinerary,Notification,Expense
from app.modules.planning.prompts import PlanDraft,PlanningResponse
from app.modules.planning.budget_planner import allocate_budget,split_equal,split_custom,simplify_debts,calculate_balances
from app.modules.planning.feasibility_checker import propose_delayed_schedule
from app.modules.tool_usage.maps_service import calculate_haversine_meters,check_geofence,haversine_km,estimate_route
from app.utils.exporter import generate_invite_code,build_invite_links,generate_invite_qr

DAY=date(2026,12,11)
TZ=ZoneInfo('Asia/Ho_Chi_Minh')
BASE='/api/v1/trips'

class FrozenDatetime(datetime):
    @classmethod
    def now(cls,tz=None):
        dt=datetime(2026,12,11,9,15,tzinfo=TZ)
        return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

@pytest.fixture
def system(monkeypatch):
    engine=create_engine('sqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool)
    @event.listens_for(engine,'connect')
    def fk(conn,_):conn.execute('PRAGMA foreign_keys=ON')
    Base.metadata.create_all(engine);Factory=sessionmaker(bind=engine,autoflush=False)
    with Factory() as db:
        for uid in ('owner','member','outsider'):
            db.add(User(id=uid,email=f'{uid}@example.com',full_name=uid,hashed_password='not-a-real-password'))
        for pid,name,lat,lng,indoor in [('p1','Bảo tàng Đà Lạt',11.94,108.44,True),('p2','Vườn hoa',11.941,108.441,False),('p3','Nhà triển lãm',11.942,108.442,True),('p4','Cà phê Đà Lạt',11.943,108.443,True)]:
            db.add(Place(id=pid,name=name,city='Đà Lạt',category='Văn hóa bản địa' if indoor else 'Thiên nhiên: Farm, hoa',address='Đà Lạt',latitude=lat,longitude=lng,open_time='08:00',close_time='20:30',ticket_price=10000,is_indoor=indoor,verification_status='verified',rating_score=4.5))
        db.commit()
    app=FastAPI();app.include_router(trips.router,prefix=BASE);app.include_router(culture_router,prefix='/api/v1')
    def session():
        with Factory() as db:yield db
    def user(x_test_user:str|None=Header(None),db:Session=Depends(get_db)):
        obj=db.get(User,x_test_user) if x_test_user else None
        if obj is None:raise HTTPException(401,'Unauthorized')
        return obj
    app.dependency_overrides[get_db]=session;app.dependency_overrides[get_current_user]=user
    weather={'rain':0,'available':True}
    async def forecast(lat,lng,start,end):
        from datetime import timedelta
        return [{'date':(start+timedelta(days=i)).isoformat(),'available':weather['available'],'rain_probability_percent':weather['rain']} for i in range((end-start).days+1)]
    async def gemini(context,**kwargs):
        plan=PlanDraft.model_validate({'days':[{'day_number':1,'stops':[{'place_id':'p1','start_time':'09:00','end_time':'10:00','ai_reason':'Bảo tàng'},{'place_id':'p2','start_time':'13:00','end_time':'14:00','ai_reason':'Vườn hoa'}]}]})
        return PlanningResponse(status='draft',plan=plan,failure=None)
    monkeypatch.setattr(trips,'datetime',FrozenDatetime);monkeypatch.setattr(trips,'get_daily_forecast',forecast);monkeypatch.setattr(trips,'generate_plan',gemini)
    # Deliberately disable live external keys even when a developer has local .env keys.
    from app.modules.tool_usage import maps_service, weather_service
    monkeypatch.setattr(maps_service.settings,'GOOGLE_MAPS_API_KEY','')
    monkeypatch.setattr(maps_service.settings,'TOMTOM_API_KEY','')
    monkeypatch.setattr(weather_service.settings,'OPENWEATHER_API_KEY','')
    monkeypatch.setattr(maps_service.settings,'GEMINI_API_KEY','')
    check_feasibility = trips.check_plan_feasibility

    async def check_with_test_routes(*args, **kwargs):
        kwargs.setdefault("route_provider", trips.get_route)
        return await check_feasibility(*args, **kwargs)

    monkeypatch.setattr(trips, "check_plan_feasibility", check_with_test_routes)
    with TestClient(app) as client:
        yield client,Factory,weather
    engine.dispose()


def headers(uid='owner'):return {'X-Test-User':uid}


def generate(client):
    response=client.post(BASE+'/generate',json={'destination':'Đà Lạt, Lâm Đồng','start_date':DAY.isoformat(),'end_date':DAY.isoformat(),'budget':2000000,'num_people':2,'travel_style':['Văn hóa'],'preferences':[],'notes':''},headers=headers())
    assert response.status_code==201,response.text
    return response.json()


def active(client):
    draft=generate(client);response=client.post(f'{BASE}/{draft["trip_id"]}/apply',json={},headers=headers());assert response.status_code==200,response.text
    return response.json()


def join(client,trip,uid='member'):
    invite=client.post(f'{BASE}/{trip["trip_id"]}/invite',json={},headers=headers());assert invite.status_code==200,invite.text
    r=client.post(f'{BASE}/join/{invite.json()["invite_code"].lower()}',json={},headers=headers(uid));assert r.status_code==200,r.text
    return invite.json(),r.json()

@pytest.mark.parametrize('amount',[0,0.01,0.02,1,3,1000000,9999999999.99])
def test_budget_exact(amount):
    pieces=allocate_budget(amount);assert sum(pieces.values())==Decimal(str(amount));assert all(x>=0 for x in pieces.values())

@pytest.mark.parametrize('amount',[100000,100001,0.01,10.25])
def test_equal_split_exact(amount):
    result=split_equal(amount,['a','b','c']);assert sum(result.values())==Decimal(str(amount));assert max(result.values())-min(result.values())<=1


def test_invalid_custom_and_duplicate():
    with pytest.raises(ValueError):split_custom(100,{'a':99})
    with pytest.raises(ValueError):split_equal(100,['a','a'])
    with pytest.raises(ValueError):split_custom(100,{'a':100.001})


def test_debt_conservation():
    balance={'A':Decimal('50000'),'B':Decimal('-20000'),'C':Decimal('-30000')}
    transfers=simplify_debts(balance);assert len(transfers)==2
    for row in transfers:balance[row['from_user_id']]+=row['amount'];balance[row['to_user_id']]-=row['amount']
    assert all(v==0 for v in balance.values())


def test_settled_not_double_counted():
    e=SimpleNamespace(payer_id='a',splits=[SimpleNamespace(user_id='a',owed_amount=Decimal(10),is_settled=True),SimpleNamespace(user_id='b',owed_amount=Decimal(10),is_settled=True),SimpleNamespace(user_id='c',owed_amount=Decimal(10),is_settled=False)])
    assert calculate_balances([e],['a','b','c'])=={'a':10,'b':0,'c':-10}


def test_geofence_boundary():
    import math
    deg=math.degrees(300/6371000)
    assert abs(calculate_haversine_meters(0,0,deg,0)-300)<1e-7
    assert check_geofence(0,0,deg*0.999,0)
    assert not check_geofence(0,0,deg*1.001,0)
    assert haversine_km((0,0),(0,180))>20000
    with pytest.raises(ValueError):haversine_km((float('nan'),0),(0,0))
    assert estimate_route((0,0),(0,0))['verified'] is False


def test_invite_and_qr(monkeypatch):
    code=generate_invite_code();assert code.startswith('TW-') and len(code)==10
    monkeypatch.setenv('TRIPWISE_WEB_JOIN_URL','https://example.org/home.html')
    links=build_invite_links(code);assert links['invite_link'].endswith('?join_code='+code)
    assert links['deep_link']=='tripwise://join/'+code
    assert generate_invite_qr(links['invite_link']).startswith('data:image/png;base64,')


def test_generate_apply_list_and_access(system):
    client,_,_=system;draft=generate(client);tid=draft['trip_id'];assert draft['status']=='DRAFT' and len(draft['days'][0]['items'])==2
    assert client.get(f'{BASE}/{tid}',headers=headers('outsider')).status_code==404
    assert client.get(f'{BASE}/{tid}').status_code==401
    assert client.post(f'{BASE}/{tid}/apply',json={},headers=headers()).json()['status']=='ACTIVE'
    assert client.get(BASE,headers=headers()).json()['total']==1
    assert client.get(BASE,headers=headers('outsider')).json()['total']==0


def test_join_duplicates_and_shared_trip(system):
    client,_,_=system;trip=active(client);invite,r=join(client,trip);tid=trip['trip_id'];assert r['trip_id']==tid and len(r['members'])==2
    assert client.post(f'{BASE}/join/{invite["invite_code"]}',json={},headers=headers('member')).status_code==409
    assert client.post(f'{BASE}/join/INVALID',json={},headers=headers('outsider')).status_code==404
    assert client.get(f'{BASE}/{tid}',headers=headers('member')).json()['trip_id']==tid


def test_checkin_outside_and_wrong_trip(system):
    client,_,_=system;trip=active(client);tid=trip['trip_id'];item=trip['days'][0]['items'][0]['item_id'];url=f'{BASE}/{tid}/items/{item}/checkin'
    assert client.post(url,json={'latitude':0,'longitude':0},headers=headers()).status_code==400
    assert client.post(url,json={'latitude':11.94,'longitude':108.44},headers=headers('outsider')).status_code==404
    assert client.post(url,json={'latitude':91,'longitude':108.44},headers=headers()).status_code==422
    assert client.post(url,json={'latitude':11.94,'longitude':108.44,'accuracy_meters':150},headers=headers()).status_code==422


def test_checkin_shift_progress_duplicate_and_persistence(system):
    client,Factory,_=system;trip=active(client);join(client,trip);tid=trip['trip_id'];first=trip['days'][0]['items'][0]['item_id'];url=f'{BASE}/{tid}/items/{first}/checkin';body={'latitude':11.94,'longitude':108.44,'accuracy_meters':15}
    a=client.post(url,json=body,headers=headers());assert a.status_code==200,a.text;a=a.json()
    assert a['checked_in_count']==1 and a['total_members']==2 and a['schedule_adjusted'] and a['updated_items'][0]['start_time']=='09:15'
    assert client.post(url,json=body,headers=headers()).status_code==409
    b=client.post(url,json=body,headers=headers('member'));assert b.status_code==200,b.text;b=b.json();assert b['checked_in_count']==2 and not b['schedule_adjusted']
    assert client.get(url,headers=headers('member')).json()['checked_in_count']==2
    assert client.get(f'{BASE}/{tid}',headers=headers('member')).json()['days'][0]['items'][1]['start_time']=='13:15'
    with Factory() as db:assert db.query(ActivityCheckin).count()==2


def test_schedule_reject_closing_or_protected():
    rows=[{'id':'x','day_number':1,'order_index':0,'status':'PENDING','place_id':'p','start_time':'09:00','end_time':'10:00'}]
    assert not propose_delayed_schedule(rows,'x',10*60,{'p':{'open_time':'08:00','close_time':'10:30'}})[0]
    assert not propose_delayed_schedule(rows,'x',10*60,{'p':{'open_time':'08:00','close_time':'20:00'}},{'x'})[0]


def test_notice_refresh_resolve_and_per_user_read(system, monkeypatch):
    async def verified_route(origin, destination, mode="driving"):
        return {
            "distance_km": 1.0,
            "duration_mins": 4,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    monkeypatch.setattr(trips, "get_route", verified_route)
    client,Factory,weather=system;trip=active(client);join(client,trip);tid=trip['trip_id'];weather['rain']=90
    url=f'{BASE}/{tid}/notices/refresh';r=client.post(url,headers=headers());assert r.status_code==200,r.text;assert r.json()['created']==2
    assert client.post(url,headers=headers()).json()['created']==0
    notice_url=f'/api/v1/notifications?trip_id={tid}';n=client.get(notice_url,headers=headers()).json();assert n['unread_count']==1;n=n['notifications'][0];assert n['action_required']
    mid=client.get(notice_url,headers=headers('member')).json()['notifications'][0]['notification_id']
    assert client.patch(f'/api/v1/notifications/{mid}/read',headers=headers()).status_code==404
    assert client.patch(f'/api/v1/notifications/{n["notification_id"]}/read',headers=headers()).json()['unread_count']==0
    assert client.get(notice_url,headers=headers('member')).json()['unread_count']==1
    body={'notification_id':n['notification_id'],'item_id':n['conflict_payload']['item_id'],'accept_alternative':True}
    r=client.post(f'{BASE}/{tid}/resolve-conflict',json=body,headers=headers());assert r.status_code==200,r.text
    assert r.json()['updated_trip']['days'][0]['items'][1]['place_id'] in {'p3','p4'}
    assert client.post(f'{BASE}/{tid}/resolve-conflict',json=body,headers=headers()).status_code==409
    assert client.get(notice_url,headers=headers('member')).json()['notifications'][0]['resolved']


def test_notice_refresh_unverified_route_keeps_action_required_false(system):
    client,_,weather=system;trip=active(client);join(client,trip);tid=trip['trip_id'];weather['rain']=90
    url=f'{BASE}/{tid}/notices/refresh';r=client.post(url,headers=headers());assert r.status_code==200,r.text;assert r.json()['created']==2
    n=client.get(f'/api/v1/notifications?trip_id={tid}',headers=headers()).json()['notifications'][0]
    assert n['action_required'] is False
    assert n['conflict_payload']['verified'] is False
    assert n['conflict_payload']['suggested_place'] is None


def test_expense_equal_custom_and_permissions(system):
    client,Factory,_=system;trip=active(client);join(client,trip);tid=trip['trip_id'];url=f'{BASE}/{tid}/expenses'
    r=client.post(url,json={'title':'Ăn trưa','amount':100001,'category':'food'},headers=headers());assert r.status_code==201,r.text
    data=r.json();assert data['total_expenses']==100001 and sum(s['owed_amount'] for s in data['expense']['splits'])==100001
    assert client.post(url,json={'title':'Vé','amount':100,'split_type':'CUSTOM','splits':[{'user_id':'member','amount':99}]},headers=headers()).status_code==422
    assert client.post(url,json={'title':'Vé','amount':100,'participant_ids':['outsider']},headers=headers()).status_code==422
    assert client.post(url,json={'title':'Vé','amount':100,'payer_id':'owner'},headers=headers('member')).status_code==403
    r=client.post(url,json={'title':'Vé','amount':100000,'split_type':'CUSTOM','splits':[{'user_id':'owner','amount':40000},{'user_id':'member','amount':60000}]},headers=headers('member'));assert r.status_code==201,r.text
    assert r.json()['total_expenses']==200001
    assert abs(sum(x['net_amount'] for x in r.json()['balances']))<1e-9
    assert client.get(url,headers=headers('outsider')).status_code==404
    with Factory() as db:assert db.query(Expense).count()==2


def test_manual_edit_and_protect_checked_in(system):
    client,_,_=system;trip=active(client);tid=trip['trip_id'];items=trip['days'][0]['items'];url=f'{BASE}/{tid}/manual-edit'
    items[1]['start_time']='13:30';items[1]['end_time']='14:30'
    r=client.put(url,json={'days':[{'day_number':1,'items':items}]},headers=headers());assert r.status_code==200,r.text
    first=r.json()['updated_trip']['days'][0]['items'][0]
    r=client.post(f'{BASE}/{tid}/items/{first["item_id"]}/checkin',json={'latitude':11.94,'longitude':108.44},headers=headers());assert r.status_code==200,r.text
    latest=client.get(f'{BASE}/{tid}',headers=headers()).json()['days'][0]['items'];latest[0]['start_time']='10:00';latest[0]['end_time']='11:00'
    r=client.put(url,json={'days':[{'day_number':1,'items':latest}]},headers=headers());assert r.status_code==409,r.text


def test_export_pdf_and_explore(system):
    client,_,_=system;trip=active(client);tid=trip['trip_id']
    r=client.get(f'{BASE}/{tid}/export/pdf',headers=headers());assert r.status_code==200,r.text[:500];assert r.content.startswith(b'%PDF') and len(r.content)>1000
    assert r.headers['content-type']=='application/pdf' and 'attachment' in r.headers['content-disposition']
    assert client.get(f'{BASE}/{tid}/export/pdf',headers=headers('outsider')).status_code==404
    r=client.get('/api/v1/culture/explore',params={'destination':'Da Lat','q':'bao tang','category':'culture'});assert r.status_code==200,r.text;assert r.json()['total']==1 and r.json()['places'][0]['place_id']=='p1'


def test_weather_unavailable_does_not_invent_notice(system):
    client,_,weather=system;trip=active(client);tid=trip['trip_id'];weather.update(rain=95,available=False)
    r=client.post(f'{BASE}/{tid}/notices/refresh',headers=headers());assert r.status_code==200,r.text
    assert r.json()['created']==0 and r.json()['weather_days_available']==0


def test_optional_notification_refresh(system):
    client,_,weather=system;trip=active(client);tid=trip['trip_id'];weather['rain']=90
    r=client.get('/api/v1/notifications',params={'trip_id':tid,'refresh':'true'},headers=headers());assert r.status_code==200,r.text
    assert r.json()['unread_count']==1


def test_traffic_incident_requires_evidence(system,monkeypatch):
    client,_,_=system;trip=active(client);tid=trip['trip_id']
    async def routes(origin,destination,mode='driving'):
        congested=abs(destination[0]-11.941)<0.00001
        return {'distance_km':1,'duration_mins':25 if congested else 4,'verified':True,'traffic_status':'HEAVY' if congested else 'NORMAL','traffic_delay_mins':20 if congested else 0}
    monkeypatch.setattr(trips,'get_route',routes)
    r=client.post(f'{BASE}/{tid}/notices/refresh',headers=headers());assert r.status_code==200,r.text
    notices=client.get(f'/api/v1/notifications?trip_id={tid}',headers=headers()).json()['notifications']
    n=next(n for n in notices if n['type']=='TRAFFIC_ALERT');assert n['action_required']
    r=client.post(f'{BASE}/{tid}/resolve-conflict',json={'notification_id':n['notification_id'],'item_id':n['conflict_payload']['item_id'],'accept_alternative':True},headers=headers());assert r.status_code==200,r.text
    assert r.json()['updated_trip']['days'][0]['items'][1]['place_id']!='p2'


def test_legacy_apply_payload_and_empty_draft(system):
    client,_,_=system
    response=client.post(BASE,json={'destination':'Đà Lạt','start_date':DAY.isoformat(),'end_date':DAY.isoformat(),'budget':2000000},headers=headers());assert response.status_code==201,response.text;tid=response.json()['trip_id']
    assert client.post(f'{BASE}/{tid}/apply',json={},headers=headers()).status_code==409
    payload={'days':[{'day_number':1,'stops':[{'place_id':'p1','start_time':'09:00','end_time':'10:00','ai_reason':'Địa điểm đã chọn'}]}],'party_size':2}
    r=client.post(f'{BASE}/{tid}/apply',json=payload,headers=headers());assert r.status_code==200,r.text;assert r.json()['status']=='ACTIVE'


def test_invite_expiry_is_not_fabricated(system):
    client,_,_=system;trip=active(client);tid=trip['trip_id']
    r=client.post(f'{BASE}/{tid}/invite',json={'expires_in_hours':72},headers=headers());assert r.status_code==422
    r=client.post(f'{BASE}/{tid}/invite',json={},headers=headers());assert r.status_code==200 and r.json()['expires_at'] is None


def test_manual_edit_and_apply_refuse_duplicate_catalog_visit(system):
    client, _, _ = system
    draft = generate(client)
    url = f"{BASE}/{draft['trip_id']}"
    original = client.get(url, headers=headers()).json()["days"]

    stops = [
        {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm đã chọn."},
        {"place_id": "p1", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Điểm đã chọn."},
    ]
    apply_res = client.post(f"{url}/apply", json={"days": [{"day_number": 1, "stops": stops}]}, headers=headers())
    assert apply_res.status_code == 409 and "trùng" in apply_res.text, apply_res.text

    items = [dict(item, place_id="p1") for item in original[0]["items"]]
    edit = client.put(f"{url}/manual-edit", json={"days": [{"day_number": 1, "items": items}]}, headers=headers())
    assert edit.status_code == 409 and "trùng" in edit.text, edit.text
    assert client.get(url, headers=headers()).json()["days"] == original
