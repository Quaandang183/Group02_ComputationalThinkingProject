"""TripWise planning, group trips, check-in, conflict resolution and finance APIs."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.security import require_ai_rate_limit
from app.modules.planning.json_schemas import (CreateTripRequest, GenerateTripRequest, PlanSubmission,
    ReplanFeedbackRequest, FrontendFeedback, ManualEdit, InviteRequest, CheckinRequest,
    ResolveConflictRequest, ExpenseRequest, EmptyApply)
from app.database.connection import get_db
from app.database.models import ActivityCheckin, Expense, Itinerary, Notification, Place, Trip, TripMember, User
from app.database import queries as q
from app.modules.planning.budget_planner import allocate_budget, split_equal, split_custom, calculate_balances, simplify_debts
from app.modules.planning.feasibility_checker import check_plan_feasibility, propose_delayed_schedule, _minutes
from app.modules.planning.planning_service import generate_plan
from app.modules.planning.prompts import DraftDay, PlanDraft, format_replan_notice
from app.modules.planning.replanning_engine import propose_replacement
from app.modules.tool_usage.maps_service import calculate_haversine_meters, CHECKIN_RADIUS_METERS, get_route, estimate_route
from app.modules.tool_usage.weather_service import get_daily_forecast
from app.utils.exporter import build_invite_links, generate_invite_qr, export_trip_pdf

router=APIRouter()
LOCAL_TZ=ZoneInfo("Asia/Ho_Chi_Minh")
BUDGET_LABELS={"accommodation":"Lưu trú","transport":"Di chuyển","food":"Ăn uống","tickets":"Vé tham quan","activities":"Hoạt động / cà phê","contingency":"Dự phòng"}
FE_BUDGET_KEYS={"activities":"shopping_cafe"}


def _error(status_code:int,message:str,**extra):
    raise HTTPException(status_code,detail={"message":message,**extra} if extra else message)


def _get_trip(db:Session,trip_id:str,user:User,*,lock:bool=False,dates:bool=True)->Trip:
    if not q.is_user_in_trip(db,user.id,trip_id): _error(404,"Không tìm thấy chuyến đi")
    trip=q.lock_trip(db,trip_id) if lock else db.get(Trip,trip_id)
    if trip is None: _error(404,"Không tìm thấy chuyến đi")
    if dates and (trip.start_date is None or trip.end_date is None): _error(422,"Chuyến đi chưa có ngày hợp lệ")
    return trip


def _owner(trip:Trip,user:User):
    if trip.owner_id!=user.id: _error(403,"Chỉ chủ chuyến đi được thực hiện thao tác này")


def _editable(trip:Trip):
    if trip.status=="COMPLETED": _error(409,"Chuyến đi đã kết thúc")


def _as_date(value: date | datetime) -> date:
    """Normalize PostgreSQL DATE and SQLite datetime values to a calendar date."""
    return date(value.year, value.month, value.day)


def _days_count(trip:Trip)->int:
    count=(_as_date(trip.end_date)-_as_date(trip.start_date)).days+1
    if not 1<=count<=30: _error(422,"Chuyến đi phải từ 1 đến 30 ngày")
    return count


def _member_ids(db:Session,trip:Trip)->list[str]:
    return [m["user_id"] for m in q.list_trip_members(db,trip)]


def _meta(trip:Trip)->dict:
    return dict(trip.budget_breakdown or {})


def _party_size(db:Session,trip:Trip,requested:int=1)->int:
    return max(1,len(_member_ids(db,trip)),int(_meta(trip).get("_party_size",1)),requested)


def _store_meta(trip:Trip,**data):
    # JSON columns are reassigned, not mutated in place (SQLAlchemy change tracking).
    trip.budget_breakdown={**_meta(trip),**data}


def _city(city:str)->str:
    # The catalog is seeded as Đà Lạt while FE sends Đà Lạt, Lâm Đồng.
    return city.split(",",1)[0].strip()


def _iso(dt:datetime | None)->str | None:
    if not dt:return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).isoformat()


def _place_category(p:Place)->str:
    label=(p.category or "").casefold()
    for patterns,category in [(('hotel','homestay','lưu trú','khách sạn'),'accommodation'),(('cà phê','cafe','coffee','shopping','mua sắm'),'shopping_cafe'),(('food','ẩm thực','nhà hàng'),'food'),(('culture','văn hóa','kiến trúc'),'culture'),(('nature','thiên nhiên'),'nature')]:
        if any(s in label for s in patterns): return category
    return "tickets"


def place_public(p:Place)->dict:
    """Frontend names plus raw catalog category; never fabricate GPS or cost."""
    return {"place_id":p.id,"place_name":p.name,"category":_place_category(p),"source_category":p.category,
        "address":p.address,"latitude":p.latitude,"longitude":p.longitude,
        "estimated_cost":float(p.ticket_price) if p.ticket_price is not None else None,
        "opening_hours":f"{p.open_time} - {p.close_time}" if p.open_time and p.close_time else None,
        "rating":float(p.rating_score) if p.rating_score is not None else None,
        "is_indoor":p.is_indoor,"cultural_note":p.cultural_note,"image_url":p.cover_image_url or p.image_url}


def _all_places(db:Session,ids:set[str],city:str|None=None,verified:bool=False)->dict[str,Place]:
    if not ids:return {}
    query=db.query(Place).filter(Place.id.in_(ids))
    if verified:query=query.filter(Place.verification_status=="verified")
    if city:query=query.filter(Place.city.ilike(f"%{_city(city)}%"))
    return {p.id:p for p in query.all()}


def _get_verified_places(db:Session,place_ids:set[str],city:str)->dict[str,Place]:
    return _all_places(db,place_ids,city,True)


def _plan_days(plan:PlanDraft)->list[list[dict[str,Any]]]:
    return [[s.model_dump() for s in d.stops] for d in plan.days]


def _stored_plan(rows:list[Itinerary])->PlanDraft:
    days={}
    for row in rows:
        days.setdefault(row.day_number,[]).append({"place_id":row.place_id,"start_time":row.start_time,"end_time":row.end_time,"ai_reason":row.ai_reason or "Điểm đến đã lưu."})
    if not days:_error(409,"Chuyến đi chưa có lịch trình")
    try:return PlanDraft.model_validate({"days":[{"day_number":n,"stops":s} for n,s in sorted(days.items())]})
    except ValueError:_error(409,"Lịch trình đang lưu không hợp lệ")


async def _get_forecasts(start_date:date,end_date:date,places:list[Place])->list[dict[str,Any]]:
    coords=[(float(p.latitude),float(p.longitude)) for p in places if p.latitude is not None and p.longitude is not None]
    if not coords or (end_date-start_date).days<0:return []
    end_date=min(end_date,start_date+timedelta(days=15))
    try:return await get_daily_forecast(sum(x[0] for x in coords)/len(coords),sum(x[1] for x in coords)/len(coords),start_date,end_date)
    except (HTTPException,ValueError):return []


async def _check_plan(db:Session,trip:Trip,plan:PlanDraft,party_size:int,*,forecasts=None,incident=False):
    if len(plan.days)!=_days_count(trip):_error(422,"Số ngày lịch trình không khớp chuyến đi")
    ids={s.place_id for d in plan.days for s in d.stops}
    places=_get_verified_places(db,ids,trip.destination_city or "")
    if forecasts is None:forecasts=await _get_forecasts(_as_date(trip.start_date),_as_date(trip.end_date),list(places.values()))
    report=await check_plan_feasibility(_plan_days(plan),places,start_date=_as_date(trip.start_date),total_budget=float(trip.total_budget or 0),party_size=party_size,forecasts=forecasts,hard_constraints={"weather_conflicts_are_warnings":incident})
    return report,places


def _require_feasible(report):
    if not report.feasible:_error(409,"Lịch trình không khả thi",issues=report.issues)


def _warnings(report)->list[dict]:
    if report is None:return []
    return [{"warning_id":f"w{i}","type":"FEASIBILITY","severity":severity,"title":"Kiểm tra lịch trình","message":message,"suggestion":"Kiểm tra lại dữ liệu và điều chỉnh nếu cần."} for i,(severity,message) in enumerate([*(('HIGH',x) for x in report.issues),*(('MEDIUM',x) for x in report.warnings)])]


def _trip_summary(db:Session,trip:Trip,rows:list[Itinerary]|None=None)->dict:
    rows=q.list_itinerary_rows(db,trip.id) if rows is None else rows
    return {"trip_id":trip.id,"id":trip.id,"status":trip.status,"title":trip.title,"destination":trip.destination_city,
        "start_date":_as_date(trip.start_date).isoformat() if trip.start_date else None,"end_date":_as_date(trip.end_date).isoformat() if trip.end_date else None,
        "num_people":_party_size(db,trip),"member_count":len(_member_ids(db,trip)),"days_count":(_as_date(trip.end_date)-_as_date(trip.start_date)).days+1 if trip.start_date and trip.end_date else 0,
        "total_budget":float(trip.total_budget or 0),"total_estimated":sum(float(r.estimated_cost or 0) for r in rows),
        "match_score":None,"cover_image_url":None,"applied_at":_meta(trip).get("_applied_at"),"revision":int(_meta(trip).get("_revision",1))}


def _trip_detail(db:Session,trip:Trip,rows:list[Itinerary]|None=None,report=None)->dict:
    rows=q.list_itinerary_rows(db,trip.id) if rows is None else rows
    places=_all_places(db,{r.place_id for r in rows if r.place_id})
    result=_trip_summary(db,trip,rows); members=_member_ids(db,trip)
    counts={}
    if rows:
        from sqlalchemy import func
        counts=dict(db.query(ActivityCheckin.itinerary_id,func.count(ActivityCheckin.id)).filter(ActivityCheckin.itinerary_id.in_([r.id for r in rows]),ActivityCheckin.user_id.in_(members)).group_by(ActivityCheckin.itinerary_id).all())
    grouped={}; category_est={k:0.0 for k in BUDGET_LABELS}
    for row in rows:
        p=places.get(row.place_id); public=place_public(p) if p else {"place_id":row.place_id,"place_name":"Địa điểm không còn trong danh mục","category":"tickets"}
        try:duration=_minutes(row.end_time)-_minutes(row.start_time)
        except ValueError:duration=None
        public.update({"item_id":row.id,"start_time":row.start_time,"end_time":row.end_time,"status":row.status,"duration_minutes":duration,"travel_time_minutes":row.travel_time_mins,"distance_km":row.distance_km,"ai_reason":row.ai_reason,
            "estimated_cost":float(row.estimated_cost or 0) if p and p.ticket_price is not None else None,
            "checked_in_count":counts.get(row.id,0),"total_members":len(members)})
        grouped.setdefault(row.day_number,[]).append(public)
        category=public.get("category"); key={"shopping_cafe":"activities","culture":"tickets","nature":"tickets"}.get(category,category)
        if key in category_est and public["estimated_cost"] is not None:category_est[key]+=public["estimated_cost"]
    days=[{"day_number":n,"date":(_as_date(trip.start_date)+timedelta(days=n-1)).isoformat() if trip.start_date else None,"theme":f"Ngày {n}","weather_forecast":None,"items":items} for n,items in sorted(grouped.items())]
    total=float(trip.total_budget or 0); estimate=result["total_estimated"]; alloc=allocate_budget(trip.total_budget or 0)
    result.update({"days":days,"members":q.list_trip_members(db,trip),"budget_summary":{"currency":"VND","total_budget":total,"total_estimated":estimate,"remaining_budget":total-estimate,"per_person_estimated":estimate/result["num_people"],"estimate_scope":"known_ticket_costs_only","categories":[{"key":FE_BUDGET_KEYS.get(k,k),"label":BUDGET_LABELS[k],"allocated":float(v),"estimated":category_est[k],"percentage":round(float(v)/total*100,2) if total else 0} for k,v in alloc.items()]},
        "checklist":[i if isinstance(i,dict) else {"checklist_id":f"chk_{j+1}","label":str(i),"category":"Chuẩn bị","checked":False} for j,i in enumerate(trip.checklist_items or [])],
        "travel_style":_meta(trip).get("_travel_style",[]),"preferences":_meta(trip).get("_preferences",[]),"notes":_meta(trip).get("_notes",""),
        "feasibility_warnings":_warnings(report) if report is not None else _meta(trip).get("_warnings",[]),"rejection_reason_chips":["Quá đông đúc","Không gian chưa chill","Chi phí cao","Di chuyển hơi dày","Muốn thêm điểm văn hóa địa phương"]})
    return result


async def _route_between(a:Place|None,b:Place|None)->dict:
    if a is None or b is None:return {"distance_km":0.0,"duration_mins":0,"verified":False}
    try:
        origin=(float(a.latitude),float(a.longitude)); dest=(float(b.latitude),float(b.longitude))
        try:return await get_route(origin,dest,"driving")
        except HTTPException:return estimate_route(origin,dest)
    except (TypeError,ValueError):return {"distance_km":0.0,"duration_mins":0,"verified":False}


async def _write_plan(db:Session,trip:Trip,plan:PlanDraft,places:dict[str,Place],party_size:int,*,existing_ids:dict[tuple[int,int],str]|None=None):
    """Save rows; protect checked-in/visited stops and IDs referenced by expenses."""
    rows=q.list_itinerary_rows(db,trip.id); byid={r.id:r for r in rows}; used=set()
    protected={id for (id,) in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(byid)).distinct().all()}
    protected|={id for (id,) in db.query(Expense.itinerary_id).filter(Expense.trip_id==trip.id,Expense.itinerary_id.isnot(None)).all()}
    protected|={r.id for r in rows if r.status not in (None,"PENDING")}
    result=[]
    for day in plan.days:
        previous=None
        for index,stop in enumerate(day.stops):
            p=places.get(stop.place_id)
            if not p:_error(422,"Địa điểm chưa được xác minh")
            row=byid.get((existing_ids or {}).get((day.day_number,index)))
            if row is not None:
                if row.id in used:_error(422,"Trùng item_id")
                if row.id in protected and (row.place_id,row.day_number,row.order_index,row.start_time,row.end_time)!=(p.id,day.day_number,index,stop.start_time,stop.end_time):_error(409,"Không thể sửa điểm đã check-in hoặc có chi phí đã ghi nhận")
                used.add(row.id)
            else:row=Itinerary(trip_id=trip.id,status="PENDING"); db.add(row)
            leg=await _route_between(previous,p)
            row.place_id=p.id;row.day_number=day.day_number;row.order_index=index;row.start_time=stop.start_time;row.end_time=stop.end_time;row.ai_reason=stop.ai_reason
            row.travel_time_mins=leg["duration_mins"];row.distance_km=leg["distance_km"];row.estimated_cost=float(p.ticket_price or 0)*party_size
            previous=p;result.append(row)
    if protected-used:_error(409,"Không thể xóa điểm đã check-in hoặc gắn chi phí")
    for old in rows:
        if old.id not in used:db.delete(old)
    db.flush()
    return result


async def _generate(db:Session,trip:Trip,notes:str,party_size:int,*,required_ids:set[str]|None=None,excluded_ids:set[str]|None=None):
    places=db.query(Place).filter(Place.verification_status=="verified",Place.city.ilike(f"%{_city(trip.destination_city or '')}%")).order_by(Place.rating_score.desc().nullslast(),Place.id).limit(100).all()
    # Include already selected required locations even if their rating is lower.
    known={p.id:p for p in places}; known.update(_get_verified_places(db,required_ids or set(),trip.destination_city or ""))
    if not known:_error(422,"Không có địa điểm đã xác minh cho điểm đến")
    if (required_ids or set())-known.keys():_error(422,"Điểm bắt buộc không còn hợp lệ")
    candidates=[]
    for p in known.values():
        d=place_public(p);d.update({"id":p.id,"name":p.name,"city":p.city,"category":p.category,"open_time":p.open_time,"close_time":p.close_time,"ticket_price":p.ticket_price,"avg_duration_mins":p.avg_duration_mins,"tags":p.tags or [],"rating_score":float(p.rating_score) if p.rating_score is not None else None});candidates.append(d)
    response=await generate_plan({"destination_city":trip.destination_city,"start_date":_as_date(trip.start_date).isoformat(),"end_date":_as_date(trip.end_date).isoformat(),"number_of_days":_days_count(trip),"party_size":party_size,"total_budget_vnd":float(trip.total_budget or 0),"budget_breakdown_vnd":{k:float(v) for k,v in allocate_budget(trip.total_budget or 0).items()},"user_notes":notes,"places":candidates},allowed_place_ids=set(known),expected_days=_days_count(trip),required_place_ids=required_ids,excluded_place_ids=excluded_ids)
    if response.status=="no_plan":_error(422,response.failure.reason)
    return response.plan


async def _save_draft(db:Session,trip:Trip,plan:PlanDraft,party_size:int):
    report,places=await _check_plan(db,trip,plan,party_size)
    if not report.feasible and any(s.place_id not in places for d in plan.days for s in d.stops):_error(422,"AI trả về địa điểm không hợp lệ")
    await _write_plan(db,trip,plan,places,party_size)
    _store_meta(trip,_party_size=party_size,_warnings=_warnings(report))
    from app.modules.planning.checklist_generator import generate_checklist,DayForecast
    forecasts=await _get_forecasts(_as_date(trip.start_date),_as_date(trip.end_date),list(places.values()))
    forecasts=[DayForecast.model_validate({k:v for k,v in f.items() if k in DayForecast.model_fields}) for f in forecasts]
    trip.checklist_items=generate_checklist([_as_date(trip.start_date)+timedelta(days=i) for i in range(_days_count(trip))],forecasts,places.values(),destination_city=trip.destination_city)
    return report


@router.post("",status_code=201)
def create_trip(payload:CreateTripRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=q.create_trip(db,owner_id=user.id,title=payload.title or f"Khám phá {payload.destination}",destination_city=_city(payload.destination),start_date=datetime.combine(payload.start_date,time.min),end_date=datetime.combine(payload.end_date,time.min),total_budget=payload.budget)
    trip.budget_breakdown={**{k:float(v) for k,v in allocate_budget(payload.budget).items()},"_party_size":payload.num_people,"_travel_style":payload.travel_style,"_preferences":payload.preferences,"_notes":payload.notes,"_revision":1}
    db.commit();return _trip_detail(db,trip)


@router.post("/generate",status_code=201,dependencies=[Depends(require_ai_rate_limit)])
async def create_and_generate(payload:CreateTripRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """Frontend Week 2 compatibility: create a DB-backed DRAFT, not a fake ID."""
    trip=q.create_trip(db,owner_id=user.id,title=payload.title or f"Khám phá {payload.destination}",destination_city=_city(payload.destination),start_date=datetime.combine(payload.start_date,time.min),end_date=datetime.combine(payload.end_date,time.min),total_budget=payload.budget)
    trip.budget_breakdown={**{k:float(v) for k,v in allocate_budget(payload.budget).items()},"_party_size":payload.num_people,"_travel_style":payload.travel_style,"_preferences":payload.preferences,"_notes":payload.notes,"_revision":1}
    notes="\n".join([payload.notes,"Phong cách: "+", ".join(payload.travel_style),"Sở thích: "+", ".join(payload.preferences)])
    plan=await _generate(db,trip,notes,payload.num_people); report=await _save_draft(db,trip,plan,payload.num_people)
    db.commit();return _trip_detail(db,trip,report=report)


@router.get("")
def list_trips(status:Literal["DRAFT","ACTIVE","COMPLETED"]|None=None,limit:int=Query(20,ge=1,le=100),offset:int=Query(0,ge=0),db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    query=db.query(Trip).filter(or_(Trip.owner_id==user.id,Trip.id.in_(db.query(TripMember.trip_id).filter(TripMember.user_id==user.id))))
    if status:query=query.filter(Trip.status==status)
    total=query.count();trips=query.order_by(Trip.created_at.desc(),Trip.id).offset(offset).limit(limit).all()
    return {"total":total,"items":[_trip_summary(db,t) for t in trips]}


@router.post("/join/{invite_code}")
def join_trip(invite_code:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    try:
        trip=q.add_trip_member_by_invite_code(db,invite_code,user.id)
        # A growing group must see the same recalculated known-ticket estimate.
        party=_party_size(db,trip)
        rows=q.list_itinerary_rows(db,trip.id)
        catalog=_all_places(db,{r.place_id for r in rows if r.place_id})
        for row in rows:
            place=catalog.get(row.place_id)
            if place and place.ticket_price is not None:
                row.estimated_cost=float(place.ticket_price)*party
        warnings=list(_meta(trip).get("_warnings",[]))
        if sum(float(r.estimated_cost or 0) for r in rows)>float(trip.total_budget or 0):
            warnings.append({"warning_id":"group_budget","type":"BUDGET","severity":"HIGH","title":"Nhóm tăng thành viên","message":"Chi phí vé đã biết vượt ngân sách sau khi thêm thành viên.","suggestion":"Xem lại ngân sách nhóm."})
        _store_meta(trip,_party_size=party,_warnings=warnings)
        db.commit()
    except LookupError as e:_error(404,str(e))
    except (ValueError,IntegrityError) as e:
        db.rollback();_error(409,str(e) if isinstance(e,ValueError) else "Không thể tham gia hoặc đã là thành viên")
    return {"trip_id":trip.id,"joined":True,"trip_summary":_trip_summary(db,trip),"members":q.list_trip_members(db,trip)}


@router.get("/{trip_id}")
def get_trip_detail(trip_id:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    return _trip_detail(db,_get_trip(db,trip_id,user,dates=False))


@router.post("/{trip_id}/generate",dependencies=[Depends(require_ai_rate_limit)])
async def generate_trip_plan(trip_id:str,payload:GenerateTripRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True);_owner(trip,user)
    if trip.status!="DRAFT":_error(409,"Chỉ tạo lại lịch nháp")
    party=_party_size(db,trip,payload.party_size);plan=await _generate(db,trip,payload.notes,party);report=await _save_draft(db,trip,plan,party)
    db.commit();return {**_trip_detail(db,trip,report=report),"plan":plan.model_dump(mode="json"),"feasibility":report.as_dict()}


@router.put("/{trip_id}/manual-edit")
async def validate_manual_edit(trip_id:str,payload:ManualEdit|PlanSubmission,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True);_editable(trip);plan=payload.as_plan()
    party=_party_size(db,trip,payload.party_size if isinstance(payload,PlanSubmission) else 1);report,places=await _check_plan(db,trip,plan,party)
    if isinstance(payload,PlanSubmission):return {"status":"DRAFT","plan":plan.model_dump(mode="json"),"feasibility":report.as_dict()}
    _require_feasible(report)
    ids={(d.day_number,i):item.item_id for d in payload.days for i,item in enumerate(d.items) if item.item_id}
    await _write_plan(db,trip,plan,places,party,existing_ids=ids);_store_meta(trip,_revision=int(_meta(trip).get("_revision",1))+1,_warnings=_warnings(report));db.commit()
    return {"saved":True,"updated_trip":_trip_detail(db,trip,report=report),"feasibility_warnings":_warnings(report)}


@router.post("/{trip_id}/replan-feedback",dependencies=[Depends(require_ai_rate_limit)])
async def replan_feedback(trip_id:str,payload:ReplanFeedbackRequest|FrontendFeedback,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True);_editable(trip)
    if isinstance(payload,ReplanFeedbackRequest):
        plan=payload.plan.as_plan();party=_party_size(db,trip,payload.plan.party_size)
        if payload.day_number>len(plan.days):_error(422,"Ngày không hợp lệ")
        day=plan.days[payload.day_number-1]
        if payload.stop_index>=len(day.stops) or day.stops[payload.stop_index].place_id!=payload.rejected_place_id:_error(409,"Phản hồi không khớp địa điểm")
        affected=db.get(Place,payload.rejected_place_id)
        if not affected:_error(404,"Không tìm thấy địa điểm")
        candidates=db.query(Place).filter(Place.verification_status=="verified",Place.city.ilike(f"%{_city(trip.destination_city)}%")).all()
        forecasts=await _get_forecasts(_as_date(trip.start_date),_as_date(trip.end_date),[affected])
        async def check(candidate):return (await _check_plan(db,trip,candidate,party,forecasts=forecasts))[0]
        rain=any(x in payload.feedback_reason.casefold() for x in ("mưa","rain","ngoài trời","outdoor"))
        result=await propose_replacement(plan,day_number=payload.day_number,stop_index=payload.stop_index,affected_place=affected,candidates=candidates,check_feasible=check,trigger="rain" if rain else "feedback")
        if result.plan is None:return {"status":"no_replacement","message":"Không có phương án thay thế khả thi"}
        return {"status":"DRAFT","plan":result.plan.model_dump(mode="json"),"replacement_place_id":result.candidate.id,"feasibility":result.report.as_dict()}
    _owner(trip,user)
    if trip.status!="DRAFT":_error(409,"Dùng manual-edit hoặc resolve-conflict cho lịch đã áp dụng")
    rows=q.list_itinerary_rows(db,trip.id);old={r.id:r for r in rows};requested=set(payload.rejected_item_ids)
    if requested-old.keys():_error(422,"item_id không thuộc chuyến đi")
    excluded={old[i].place_id for i in requested};required={r.place_id for r in rows if r.id not in requested}-excluded if requested else set()
    notes="\n".join([_meta(trip).get("_notes",""),"Phản hồi: "+"; ".join(payload.selected_reasons),payload.custom_feedback]);party=_party_size(db,trip)
    plan=await _generate(db,trip,notes,party,required_ids=required,excluded_ids=excluded);report=await _save_draft(db,trip,plan,party);_store_meta(trip,_revision=int(_meta(trip).get("_revision",1))+1);db.commit()
    return {**_trip_detail(db,trip,report=report),"replan_summary":"Đã tạo lịch nháp mới theo phản hồi."}


@router.post("/{trip_id}/apply")
async def apply_trip_plan(trip_id:str,payload:PlanSubmission|EmptyApply|None=Body(default=None),db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True);_owner(trip,user);_editable(trip)
    if isinstance(payload,EmptyApply):
        payload=None
    if trip.status=="ACTIVE":
        if payload is not None:_error(409,"Lịch đã áp dụng; dùng manual-edit")
        return _trip_detail(db,trip)
    rows=q.list_itinerary_rows(db,trip.id);plan=payload.as_plan() if payload else _stored_plan(rows);party=_party_size(db,trip,payload.party_size if payload else 1)
    report,places=await _check_plan(db,trip,plan,party);_require_feasible(report)
    if payload is not None:await _write_plan(db,trip,plan,places,party)
    else:
        for row in rows:
            place=places.get(row.place_id)
            if place is not None: row.estimated_cost=float(place.ticket_price or 0)*party
    trip.status="ACTIVE";_store_meta(trip,_party_size=party,_applied_at=datetime.now(timezone.utc).isoformat(),_warnings=_warnings(report));db.commit()
    return {**_trip_detail(db,trip,report=report),"warnings":report.warnings}


@router.post("/{trip_id}/invite")
def invite_group(trip_id:str,payload:InviteRequest=Body(default_factory=InviteRequest),db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,dates=False);_editable(trip)
    if payload.expires_in_hours is not None:_error(422,"Schema DB hiện chưa hỗ trợ hạn mã mời")
    links=build_invite_links(trip.invite_code)
    return {"trip_id":trip.id,"invite_code":trip.invite_code,**links,"qr_data_url":generate_invite_qr(links["invite_link"]),"expires_at":None,"members":q.list_trip_members(db,trip)}


@router.post("/{trip_id}/items/{item_id}/checkin")
async def check_in(trip_id:str,item_id:str,payload:CheckinRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """Use server clock, catalog coordinates, exact 300m threshold and unique constraint."""
    trip=_get_trip(db,trip_id,user,lock=True)
    if trip.status!="ACTIVE":_error(409,"Chỉ check-in chuyến đi ACTIVE")
    rows=q.list_itinerary_rows(db,trip.id);item=next((r for r in rows if r.id==item_id),None)
    if item is None:_error(404,"Không tìm thấy điểm trong chuyến đi")
    if item.status in ("COMPLETED","SKIPPED"):_error(409,"Điểm đã kết thúc hoặc bị bỏ qua")
    if db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id==item_id,ActivityCheckin.user_id==user.id).first():_error(409,"Bạn đã check-in tại điểm này",code="ALREADY_CHECKED_IN")
    now=datetime.now(LOCAL_TZ);day=_as_date(trip.start_date)+timedelta(days=item.day_number-1)
    if now.date()!=day:_error(409,"Chỉ check-in vào đúng ngày tham quan")
    place=db.get(Place,item.place_id)
    if not place or place.verification_status!="verified" or place.latitude is None or place.longitude is None:_error(422,"Chưa có tọa độ địa điểm đã xác minh")
    try:distance=calculate_haversine_meters(payload.latitude,payload.longitude,float(place.latitude),float(place.longitude))
    except (ValueError,TypeError):_error(422,"Tọa độ địa điểm không hợp lệ")
    if payload.accuracy_meters is not None and payload.accuracy_meters>100:_error(422,"GPS chưa đủ chính xác; thử định vị lại",code="GPS_LOW_ACCURACY")
    if distance>CHECKIN_RADIUS_METERS:_error(400,f"Bạn cách {place.name} khoảng {round(distance)}m; yêu cầu trong 300m",code="CHECKIN_OUT_OF_RANGE",distance_meters=round(distance,2),max_allowed=300)
    members=_member_ids(db,trip);previous=q.count_item_checkins(db,item_id,members)
    try:actual=now.hour*60+now.minute;start=_minutes(item.start_time);_minutes(item.end_time)
    except ValueError:_error(409,"Khung giờ của điểm chưa hợp lệ")
    late=actual>start;updates=[];warnings=[]
    if late and previous==0:
        places=_all_places(db,{r.place_id for r in rows if r.place_id})
        protected={r[0] for r in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_([x.id for x in rows])).distinct().all()}
        protected|={r[0] for r in db.query(Expense.itinerary_id).filter(Expense.trip_id==trip.id,Expense.itinerary_id.isnot(None)).all()}
        updates,warnings=propose_delayed_schedule(rows,item_id,actual,places,protected)
        if updates:
            # Delay preserves existing travel gaps, but re-check the updated day using current evidence.
            change={u["item_id"]:u for u in updates};day_rows=[r for r in rows if r.day_number==item.day_number]
            stops=[{"place_id":r.place_id,"start_time":change.get(r.id,{}).get("start_time",r.start_time),"end_time":change.get(r.id,{}).get("end_time",r.end_time)} for r in day_rows]
            forecasts=await _get_forecasts(day,day,list(places.values()))
            report=await check_plan_feasibility([stops],places,start_date=day,total_budget=float(trip.total_budget or 0),party_size=_party_size(db,trip),forecasts=forecasts)
            if not report.feasible:
                warnings.extend(report.issues);updates=[]
            else:
                warnings.extend(report.warnings)
                for row in day_rows:
                    if row.id in change:row.start_time=change[row.id]["start_time"];row.end_time=change[row.id]["end_time"]
    try:
        record=q.record_activity_checkin(db,item.id,user.id,payload.latitude,payload.longitude,now.astimezone(timezone.utc).replace(tzinfo=None))
        item.status="IN_PROGRESS"
        count=q.count_item_checkins(db,item_id,members)
        if late and previous==0:
            for uid in members:
                db.add(Notification(trip_id=trip.id,user_id=uid,type="CHECKIN",title="Check-in trễ",message=(f"Lịch trình đã dời {actual-start} phút." if updates else "Đã check-in nhưng chưa thể tự dời lịch. Hãy kiểm tra lại quỹ thời gian."),action_payload={"item_id":item.id,"schedule_adjusted":bool(updates)},is_read=False))
        if updates:_store_meta(trip,_revision=int(_meta(trip).get("_revision",1))+1)
        db.commit()
    except IntegrityError:
        db.rollback();_error(409,"Bạn đã check-in hoặc dữ liệu vừa thay đổi",code="ALREADY_CHECKED_IN")
    return {"trip_id":trip.id,"item_id":item.id,"checked_in":True,"checked_in_at":_iso(record.checked_in_at),"distance_meters":round(distance,2),"checked_in_count":count,"total_members":len(members),"progress_label":f"{count}/{len(members)} thành viên đã đến","time_status":"DELAYED" if late else "ON_TIME","schedule_adjusted":bool(updates),"updated_items":updates,"warnings":list(dict.fromkeys(warnings))}


@router.get("/{trip_id}/items/{item_id}/checkin")
def checkin_progress(trip_id:str,item_id:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,dates=False)
    if not db.query(Itinerary.id).filter(Itinerary.id==item_id,Itinerary.trip_id==trip.id).first():_error(404,"Không tìm thấy điểm trong chuyến đi")
    ids=_member_ids(db,trip);count=q.count_item_checkins(db,item_id,ids)
    record=db.query(ActivityCheckin).filter(ActivityCheckin.itinerary_id==item_id,ActivityCheckin.user_id==user.id).first()
    return {"trip_id":trip.id,"item_id":item_id,"user_checked_in":record is not None,"checked_in_at":_iso(record.checked_in_at) if record else None,"checked_in_count":count,"total_members":len(ids),"progress_label":f"{count}/{len(ids)} thành viên đã đến"}


async def _suggest_incident(db:Session,trip:Trip,rows:list[Itinerary],item:Itinerary,trigger:str,forecasts:list[dict]):
    plan=_stored_plan(rows);place=db.get(Place,item.place_id)
    if not place:return None
    same_day=[r for r in rows if r.day_number==item.day_number];index=next(i for i,r in enumerate(same_day) if r.id==item.id)
    candidates=db.query(Place).filter(Place.verification_status=="verified",Place.city.ilike(f"%{_city(trip.destination_city)}%")).all();party=_party_size(db,trip)
    async def check(candidate):
        report,catalog=await _check_plan(db,trip,candidate,party,forecasts=forecasts,incident=True)
        if trigger=="traffic" and index>0:
            stops=candidate.days[item.day_number-1].stops
            leg=await _route_between(catalog.get(stops[index-1].place_id),catalog.get(stops[index].place_id))
            if not leg.get("verified") or leg.get("traffic_status")!="NORMAL":
                report.feasible=False;report.issues.append("Chưa xác minh được tuyến thay thế không ùn tắc")
        return report
    return await propose_replacement(plan,day_number=item.day_number,stop_index=index,affected_place=place,candidates=candidates,check_feasible=check,trigger=trigger,radius_km=5,max_attempts=5)


@router.post("/{trip_id}/notices/refresh")
async def refresh_smart_notices(trip_id:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """Explicit refresh; only real provider evidence creates weather/traffic warnings."""
    trip=_get_trip(db,trip_id,user,lock=True)
    if trip.status!="ACTIVE":_error(409,"Chỉ cập nhật cảnh báo cho lịch ACTIVE")
    rows=q.list_itinerary_rows(db,trip.id);places=_all_places(db,{r.place_id for r in rows if r.place_id});today=datetime.now(LOCAL_TZ).date();now=datetime.now(LOCAL_TZ);now_mins=now.hour*60+now.minute
    forecasts=await _get_forecasts(_as_date(trip.start_date),_as_date(trip.end_date),list(places.values()));byday={x.get("date"):x for x in forecasts};members=_member_ids(db,trip)
    protected={r[0] for r in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_([r.id for r in rows])).distinct().all()}
    existing=db.query(Notification).filter(Notification.trip_id==trip.id,Notification.type.in_(["WEATHER","TRAFFIC","CLOSED"])).all()
    # Dedupe by item + current place + trigger; read flags never reset on refresh.
    keys={(n.user_id,(n.action_payload or {}).get("item_id"),(n.action_payload or {}).get("affected_place_id"),(n.action_payload or {}).get("trigger")) for n in existing}
    previous_by_day={};created=0;checked=0;available_weather=sum(bool(x.get("available")) for x in forecasts);traffic_checked=0
    for item in rows:
        previous=previous_by_day.get(item.day_number);previous_by_day[item.day_number]=item
        place=places.get(item.place_id);day=_as_date(trip.start_date)+timedelta(days=item.day_number-1)
        if not place or item.id in protected or item.status not in ("PENDING",None) or day<today:continue
        try:
            if day==today and _minutes(item.end_time)<=now_mins:continue
        except ValueError:continue
        checked+=1;triggers=[];forecast=byday.get(day.isoformat())
        if forecast and forecast.get("available") and float(forecast.get("rain_probability_percent") or 0)>=70 and place.is_indoor is not True:
            triggers.append(("rain",f"Dự báo ngày {day.isoformat()} có xác suất mưa tối đa {forecast['rain_probability_percent']}%; đây là dự báo theo ngày, không phải theo giờ tham quan."))
        if day==today and previous and places.get(previous.place_id):
            route=await _route_between(places[previous.place_id],place)
            if route.get("traffic_status") in ("HEAVY","NORMAL"):traffic_checked+=1
            if route.get("traffic_status")=="HEAVY":triggers.append(("traffic",f"Google Routes hiện báo chậm khoảng {route['traffic_delay_mins']} phút trên chặng này."))
        if place.verification_status!="verified":triggers.append(("closure","Địa điểm không còn trạng thái đã xác minh; cần kiểm tra lại, chưa khẳng định đã đóng cửa."))
        for trigger,evidence in triggers:
            recipients=[uid for uid in members if (uid,item.id,item.place_id,trigger) not in keys]
            if not recipients:continue
            suggestion=await _suggest_incident(db,trip,rows,item,trigger,forecasts);candidate=suggestion.candidate if suggestion else None
            if trigger=="closure":title="Cần xác minh địa điểm";message=f"Kiểm tra lại {place.name}."
            else:title,message=format_replan_notice(trigger,place.name,candidate.name if candidate else None)
            action={"item_id":item.id,"affected_place_id":item.place_id,"trigger":trigger,"suggested_place_id":candidate.id if candidate else None,"verified":bool(suggestion and suggestion.report and suggestion.report.verified),"resolved":False,"start_time":item.start_time,"end_time":item.end_time}
            for uid in recipients:
                db.add(Notification(trip_id=trip.id,user_id=uid,type={"rain":"WEATHER","traffic":"TRAFFIC","closure":"CLOSED"}[trigger],title=title,message=message+" "+evidence,action_payload=action.copy(),is_read=False));created+=1;keys.add((uid,item.id,item.place_id,trigger))
    db.commit();return {"trip_id":trip.id,"created":created,"items_checked":checked,"weather_days_available":available_weather,"traffic_legs_checked":traffic_checked,"unread_count":q.count_unread_notifications(db,user.id,trip.id)}


@router.post("/{trip_id}/resolve-conflict",dependencies=[Depends(require_ai_rate_limit)])
async def resolve_conflict(trip_id:str,payload:ResolveConflictRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True)
    if trip.status!="ACTIVE":_error(409,"Chỉ xử lý lịch ACTIVE")
    notice=db.query(Notification).filter(Notification.id==payload.notification_id,Notification.user_id==user.id,Notification.trip_id==trip.id).first()
    if not notice:_error(404,"Không tìm thấy thông báo")
    action=dict(notice.action_payload or {});item_id=action.get("item_id")
    if action.get("resolved") or action.get("dismissed"):_error(409,"Thông báo đã xử lý")
    if not item_id or notice.type not in {"WEATHER","TRAFFIC","CLOSED"}:_error(422,"Thông báo không phải đề xuất đổi điểm")
    if payload.item_id and payload.item_id!=item_id:_error(409,"item_id không khớp thông báo")
    if not payload.accept_alternative:
        notice.action_payload={**action,"dismissed":True};notice.is_read=True;db.commit()
        return {"resolved":False,"dismissed":True,"notification_id":str(notice.id),"updated_trip":_trip_detail(db,trip),"unread_count":q.count_unread_notifications(db,user.id,trip.id)}
    rows=q.list_itinerary_rows(db,trip.id);item=next((r for r in rows if r.id==item_id),None)
    if not item or item.place_id!=action.get("affected_place_id") or item.start_time!=action.get("start_time") or item.end_time!=action.get("end_time"):_error(409,"Lịch trình đã thay đổi; làm mới thông báo")
    if item.status not in (None,"PENDING") or db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id==item.id).first():_error(409,"Điểm đã check-in hoặc kết thúc")
    now=datetime.now(LOCAL_TZ)
    visit_day=_as_date(trip.start_date)+timedelta(days=item.day_number-1)
    if visit_day<now.date() or (visit_day==now.date() and _minutes(item.end_time)<=now.hour*60+now.minute):
        _error(409,"Điểm đã qua thời gian tham quan")
    candidate=db.get(Place,action.get("suggested_place_id")) if action.get("suggested_place_id") else None
    if not candidate or candidate.verification_status!="verified":_error(409,"Chưa có phương án thay thế hợp lệ")
    if action.get("trigger")=="rain" and candidate.is_indoor is not True:_error(409,"Phương án không còn phù hợp thời tiết")
    if any(r.place_id==candidate.id for r in rows):_error(409,"Địa điểm thay thế đã có trong lịch trình")
    plan=_stored_plan(rows);same_day=[r for r in rows if r.day_number==item.day_number];index=next(i for i,r in enumerate(same_day) if r.id==item.id);data=plan.model_dump()
    data["days"][item.day_number-1]["stops"][index].update(place_id=candidate.id,ai_reason="Đổi điểm theo Smart Notice đã được xác nhận.")
    new_plan=PlanDraft.model_validate(data);party=_party_size(db,trip);report,places=await _check_plan(db,trip,new_plan,party,incident=True)
    if action.get("trigger")=="traffic" and index>0:
        leg=await _route_between(places.get(same_day[index-1].place_id),candidate)
        if not leg.get("verified") or leg.get("traffic_status")!="NORMAL":_error(409,"Chưa xác minh được tuyến thay thế không ùn tắc")
    _require_feasible(report)
    ids={(r.day_number,r.order_index):r.id for r in rows};await _write_plan(db,trip,new_plan,places,party,existing_ids=ids)
    for other in db.query(Notification).filter(Notification.trip_id==trip.id).all():
        p=dict(other.action_payload or {})
        if p.get("item_id")==item_id and p.get("affected_place_id")==action.get("affected_place_id") and other.type in {"WEATHER","TRAFFIC","CLOSED"}:
            other.action_payload={**p,"resolved":True,"resolved_place_id":candidate.id};
            if other.user_id==user.id:other.is_read=True
    _store_meta(trip,_revision=int(_meta(trip).get("_revision",1))+1,_warnings=_warnings(report));db.commit()
    return {"resolved":True,"notification_id":str(notice.id),"replaced_item_id":item_id,"summary":f"Đã thay bằng {candidate.name}","updated_trip":_trip_detail(db,trip,report=report),"unread_count":q.count_unread_notifications(db,user.id,trip.id)}


def _expense_public(exp:Expense)->dict:
    return {"expense_id":exp.id,"trip_id":exp.trip_id,"payer_id":exp.payer_id,"title":exp.title,"amount":float(exp.amount),"category":exp.category,"itinerary_id":exp.itinerary_id,"split_type":exp.split_type,"created_at":_iso(exp.created_at),"splits":[{"user_id":s.user_id,"owed_amount":float(s.owed_amount),"is_settled":s.is_settled} for s in exp.splits]}


def _expenses_summary(db:Session,trip:Trip)->dict:
    rows=q.list_expenses(db,trip.id);balances=calculate_balances(rows,_member_ids(db,trip));transfers=simplify_debts(balances)
    total=sum((Decimal(str(e.amount)) for e in rows),Decimal(0));by_category={}
    for e in rows:
        key=e.category or "other";by_category[key]=by_category.get(key,Decimal(0))+Decimal(str(e.amount))
    return {"trip_id":trip.id,"currency":"VND","total_expenses":float(total),"total_budget":float(trip.total_budget or 0),"remaining_budget":float(Decimal(str(trip.total_budget or 0))-total),"expenses":[_expense_public(e) for e in rows],"by_category":{k:float(v) for k,v in by_category.items()},"balances":[{"user_id":uid,"net_amount":float(value)} for uid,value in sorted(balances.items())],"transfers":[{**t,"amount":float(t["amount"])} for t in transfers],"members":q.list_trip_members(db,trip)}


@router.get("/{trip_id}/expenses")
def get_expenses(trip_id:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    return _expenses_summary(db,_get_trip(db,trip_id,user,dates=False))


@router.post("/{trip_id}/expenses",status_code=201)
def add_expense(trip_id:str,payload:ExpenseRequest,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,lock=True,dates=False);_editable(trip);members=set(_member_ids(db,trip));payer=payload.payer_id or user.id
    if payer not in members:_error(422,"Người trả tiền không thuộc nhóm")
    if payer!=user.id and trip.owner_id!=user.id:_error(403,"Chỉ chủ nhóm được ghi khoản chi thay thành viên khác")
    if payload.itinerary_id and not db.query(Itinerary.id).filter(Itinerary.id==payload.itinerary_id,Itinerary.trip_id==trip.id).first():_error(422,"Điểm chi tiêu không thuộc chuyến đi")
    try:
        if payload.split_type=="EQUAL":
            ids=payload.participant_ids or sorted(members)
            if not set(ids)<=members:raise ValueError("Thành viên chia tiền không thuộc chuyến đi")
            shares=split_equal(payload.amount,ids)
        else:
            custom={s.user_id:s.amount for s in payload.splits or []}
            if not set(custom)<=members:raise ValueError("Thành viên chia tiền không thuộc chuyến đi")
            shares=split_custom(payload.amount,custom)
    except ValueError as exc:_error(422,str(exc))
    exp=q.create_expense_and_splits(db,trip_id=trip.id,payer_id=payer,title=payload.title,amount=payload.amount,category=payload.category,split_type=payload.split_type,shares=shares,itinerary_id=payload.itinerary_id)
    db.commit();return {"expense":_expense_public(exp),**_expenses_summary(db,trip)}


@router.get("/{trip_id}/export/pdf")
@router.get("/{trip_id}/pdf",include_in_schema=False)
def download_pdf(trip_id:str,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    trip=_get_trip(db,trip_id,user,dates=False);detail=_trip_detail(db,trip)
    if not detail["days"]:_error(409,"Chưa có lịch trình để xuất")
    detail["expenses_summary"]=_expenses_summary(db,trip)
    try:content=export_trip_pdf(detail)
    except (ImportError,RuntimeError) as exc:_error(503,f"Chưa cấu hình xuất PDF: {exc}")
    return Response(content=content,media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="TripWise-{trip.id}.pdf"',"Cache-Control":"private, no-store"})
