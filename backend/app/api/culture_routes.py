"""Cultural exploration and per-user Smart Notice endpoints."""
from __future__ import annotations
from datetime import datetime,timezone
import unicodedata
from fastapi import APIRouter,Depends,HTTPException,Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.api.trip_routes import place_public,_get_trip,_iso,refresh_smart_notices
from app.database.connection import get_db
from app.database.models import Notification,Place,User
from app.database import queries as q
from app.modules.recommendation.cultural_explorer import explore_cultural_places

router=APIRouter()


def _normal(text:str|None)->str:
    return "".join(c for c in unicodedata.normalize("NFD",(text or "").casefold().replace("đ","d")) if unicodedata.category(c)!="Mn")


@router.get("/culture/places",tags=["Culture & Smart Notice"])
def list_cultural_places(city:str=Query(min_length=1,max_length=100),limit:int=Query(default=30,ge=1,le=100),db:Session=Depends(get_db)):
    """Keep original endpoint and response shape for existing callers."""
    try:places=explore_cultural_places(db,city=city,limit=limit)
    except ValueError as exc:raise HTTPException(422,"Tham số tìm kiếm địa điểm văn hóa không hợp lệ.") from exc
    return {"city":city.strip(),"count":len(places),"places":places}


@router.get("/culture/explore")
def explore(destination:str=Query("Đà Lạt",min_length=1,max_length=100),category:str|None=Query(None,max_length=100),q:str|None=Query(None,max_length=255),limit:int=Query(100,ge=1,le=100),offset:int=Query(0,ge=0),db:Session=Depends(get_db)):
    """Search verified catalog, retain multi-label Vietnamese category data."""
    city=_normal(destination.split(",",1)[0].strip());keyword=_normal(q);cat=_normal(category)
    cat_keywords={"culture":("culture","van hoa","kien truc"),"food":("food","am thuc","nha hang"),"nature":("nature","thien nhien"),"shopping_cafe":("ca phe","cafe","coffee","mua sam","shopping"),"tickets":("attraction","check-in","tham quan","kien truc"),"accommodation":("hotel","luu tru","homestay","khach san")}
    rows=db.query(Place).filter(Place.verification_status=="verified").order_by(Place.rating_score.desc().nullslast(),Place.id).all();results=[]
    for place in rows:
        if city not in _normal(place.city):continue
        public=place_public(place);raw=_normal(place.category)
        if cat and cat!="all" and cat!=public["category"] and not any(t in raw for t in cat_keywords.get(cat,(cat,))):continue
        if keyword and keyword not in _normal(" ".join([place.name or "",place.address or "",place.category or "",place.cultural_note or ""])):continue
        # For a selected FE category, report that facet while preserving raw source_category.
        if cat in cat_keywords:public["category"]=cat
        results.append(public)
    return {"destination":destination,"total":len(results),"places":results[offset:offset+limit]}


def _notice_public(row:Notification,places:dict)->dict:
    payload=dict(row.action_payload or {});suggested=places.get(payload.get("suggested_place_id"));resolved=bool(payload.get("resolved") or payload.get("dismissed"))
    is_conflict=row.type in {"WEATHER","TRAFFIC","CLOSED"} and bool(payload.get("item_id"))
    can_act=bool(is_conflict and suggested and suggested.verification_status=="verified" and bool(payload.get("verified")) and not resolved)
    types={"WEATHER":"WEATHER_ALERT","TRAFFIC":"TRAFFIC_ALERT","GROUP":"GROUP_ACTIVITY","CHECKIN":"SCHEDULE_REMINDER","CLOSED":"SCHEDULE_REMINDER"}
    return {"notification_id":str(row.id),"trip_id":row.trip_id,"type":types.get(row.type,row.type),"title":row.title,"message":row.message,"is_read":row.is_read,"created_at":_iso(row.created_at),"resolved":resolved,"action_required":can_act,"conflict_payload":{"item_id":payload.get("item_id"),"reason":{"rain":"WEATHER_RAIN","traffic":"TRAFFIC_DELAY","closure":"PLACE_UNVERIFIED"}.get(payload.get("trigger")),"suggested_place":place_public(suggested) if suggested else None,"verified":bool(payload.get("verified"))} if is_conflict else None}


@router.get("/notifications")
async def notifications(trip_id:str|None=None,unread_only:bool=False,limit:int=Query(100,ge=1,le=100),refresh:bool=False,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """Only the authenticated user's notices; preserve read flags."""
    if trip_id:
        trip=_get_trip(db,trip_id,user,dates=False)
        if refresh and trip.status=="ACTIVE":
            await refresh_smart_notices(trip_id,db,user)
    rows=q.get_user_notifications(db,user.id,trip_id,unread_only,limit);ids={(r.action_payload or {}).get("suggested_place_id") for r in rows}-{None}
    places={p.id:p for p in db.query(Place).filter(Place.id.in_(ids)).all()} if ids else {}
    return {"unread_count":q.count_unread_notifications(db,user.id,trip_id),"notifications":[_notice_public(r,places) for r in rows]}


@router.patch("/notifications/{notification_id}/read")
def mark_read(notification_id:int,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    row=q.mark_notification_as_read(db,notification_id,user.id)
    if row is None:raise HTTPException(404,"Không tìm thấy thông báo")
    db.commit()
    return {"notification_id":str(row.id),"is_read":True,"read_at":datetime.now(timezone.utc).isoformat(),"unread_count":q.count_unread_notifications(db,user.id,row.trip_id)}
