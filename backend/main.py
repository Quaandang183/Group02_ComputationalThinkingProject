"""TripWise API entry point, with legacy /api and Frontend /api/v1 routes."""
from contextlib import asynccontextmanager
from fastapi import FastAPI,Request,APIRouter,Body,Depends,HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from starlette.exceptions import HTTPException as StarletteHTTPException
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import limiter,create_access_token
from app.database.connection import Base,engine,check_db_connection,get_db
from app.database import models
from app.api.auth_routes import (
    router as auth_router,
    RegisterRequest,
    LoginRequest,
    GoogleAuthRequest,
    UpdateProfileRequest,
    DeleteAccountRequest,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    VerifyResetOtpRequest,
    ResetPasswordRequest,
    register,
    login,
    get_google_auth_config_impl,
    google_login_impl,
    update_me_impl,
    delete_me_impl,
    change_password_impl,
    forgot_password_impl,
    verify_reset_otp_impl,
    reset_password_impl,
    UserPublic,
)
from app.api.dependencies import get_current_user
from app.api.trip_routes import router as trip_router
from app.api.culture_routes import router as culture_router
from app.api.assistant_routes import router as assistant_router

@asynccontextmanager
async def lifespan(app:FastAPI):
    Base.metadata.create_all(bind=engine)
    yield

app=FastAPI(title="TripWise AI TravelAgent API",description="Lập lịch, cộng tác nhóm và quản lý chi phí chuyến đi.",version="1.1.0",lifespan=lifespan)
app.state.limiter=limiter
app.add_middleware(SlowAPIMiddleware)

@app.exception_handler(RateLimitExceeded)
async def custom_rate_limit_handler(request:Request,exc:RateLimitExceeded):
    message="Bạn đang thao tác quá nhanh. Vui lòng thử lại sau."
    return JSONResponse(
        status_code=429,
        content={
            "detail":message,
            "error":{"code":"RATE_LIMIT_EXCEEDED","message":message,"details":[]},
        },
    )

_SENSITIVE_VALIDATION_FIELDS = (
    "password",
    "current_password",
    "new_password",
    "confirm_password",
    "hashed_password",
    "smtp_password",
    "otp",
    "reset_token",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "secret",
    "api_key",
    "card",
    "cvv",
)


def _is_sensitive_loc(loc_parts: list[str]) -> bool:
    for part in loc_parts:
        low = str(part).strip().casefold()
        if any(tok in low for tok in _SENSITIVE_VALIDATION_FIELDS):
            return True
    return False


def _sanitize_validation_msg(err_type: str, raw_msg: str, *, sensitive: bool) -> str:
    """Return a safe, user-helpful message without echoing raw user input or sensitive values."""
    if sensitive and err_type in ("value_error", "assertion_error", "json_invalid"):
        return "Giá trị không hợp lệ."
    if err_type == "json_invalid":
        return "Định dạng JSON không hợp lệ."
    # Cap length and drop any accidental newlines
    cleaned = " ".join(str(raw_msg or "Giá trị không hợp lệ").split())
    return cleaned[:300]


@app.exception_handler(RequestValidationError)
async def structured_validation_error(request: Request, exc: RequestValidationError):
    """Return allow-listed validation details and Vietnamese error envelope without echoing raw input/secrets."""
    raw_errors = exc.errors()
    safe_detail = []
    details = []
    for err in raw_errors:
        raw_loc = [part for part in err.get("loc", ()) if isinstance(part, (str, int))]
        loc_display = [str(part) for part in raw_loc if part != "body"]
        err_type = str(err.get("type", "validation_error"))
        sensitive = _is_sensitive_loc(loc_display)
        safe_msg = _sanitize_validation_msg(err_type, str(err.get("msg", "Giá trị không hợp lệ")), sensitive=sensitive)
        safe_detail.append({
            "loc": raw_loc,
            "msg": safe_msg,
            "type": err_type,
        })
        details.append({
            "field": ".".join(loc_display) if loc_display else "body",
            "message": safe_msg,
            "type": err_type,
        })
    first_field = details[0]["field"] if details else ""
    message = (
        f"Dữ liệu đầu vào không hợp lệ tại trường '{first_field}'."
        if first_field and first_field != "body"
        else "Dữ liệu đầu vào chưa hợp lệ. Vui lòng kiểm tra lại."
    )
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({
            "detail": safe_detail,
            "error": {"code": "VALIDATION_ERROR", "message": message, "details": details},
        }),
    )


@app.exception_handler(StarletteHTTPException)
async def structured_http_error(request: Request, exc: StarletteHTTPException):
    # Keep FastAPI detail for legacy clients and add the Frontend error envelope.
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message", "Yêu cầu không thành công"))
        code = str(detail.get("code", f"HTTP_{exc.status_code}"))
        details = [{"field": key, "actual": val} for key, val in detail.items() if key not in {"message", "code"}]
        if "distance_meters" in detail:
            details = [{"field": "distance_meters", "actual": detail["distance_meters"], "max_allowed": detail.get("max_allowed", 300)}]
    else:
        message, code, details = str(detail), f"HTTP_{exc.status_code}", []
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder({"detail":detail,"error":{"code":code,"message":message,"details":details}}), headers=exc.headers)

allowed_origins=list(settings.cors_origins)
if settings.APP_ENV.strip().lower()=="development":
    allowed_origins=list(dict.fromkeys(allowed_origins+["http://localhost:5173","http://127.0.0.1:5173","http://localhost","https://localhost","capacitor://localhost"]))
app.add_middleware(CORSMiddleware,allow_origins=allowed_origins,allow_credentials="*" not in allowed_origins,allow_methods=["*"],allow_headers=["*"])

# Existing API remains available. Fail on a missing import rather than silently dropping a router.
app.include_router(auth_router,prefix="/api/auth",tags=["Authentication"])
app.include_router(trip_router,prefix="/api/trips",tags=["Trips & AI Planning"],include_in_schema=False)
app.include_router(culture_router,prefix="/api",tags=["Culture & Smart Notice"],include_in_schema=False)
app.include_router(trip_router,prefix="/api/v1/trips",tags=["Trips & AI Planning"])
app.include_router(assistant_router,prefix="/api/v1/trips",tags=["Trip Assistant"])
app.include_router(culture_router,prefix="/api/v1",tags=["Culture & Smart Notice"])

# Adapter: the frontend contract expects a token on register, and user_id rather than id.
# Reuse the existing Security & DB authentication functions instead of duplicating password logic.
auth_v1=APIRouter()

def _user_json(user:UserPublic):
    return {**user.model_dump(mode="json"),"user_id":user.id}

def _auth_json(token:str,user:UserPublic):
    return {"access_token":token,"token_type":"bearer","expires_in":settings.ACCESS_TOKEN_EXPIRE_MINUTES*60,"user":_user_json(user)}

@auth_v1.post("/register",status_code=201)
def register_v1(payload:RegisterRequest,db:Session=Depends(get_db)):
    user=register(payload,db)
    return _auth_json(create_access_token({"sub":user.id,"tv":0}),user)

@auth_v1.post("/login")
def login_v1(payload:LoginRequest,db:Session=Depends(get_db)):
    result=login(payload,db)
    return _auth_json(result.access_token,result.user)

@auth_v1.get("/google/config")
def google_config_v1():
    return get_google_auth_config_impl()

@auth_v1.post("/google")
def google_login_v1(payload:GoogleAuthRequest,db:Session=Depends(get_db)):
    result=google_login_impl(payload,db)
    return _auth_json(result.access_token,result.user)

@auth_v1.get("/me")
def me_v1(user:models.User=Depends(get_current_user)):
    return _user_json(UserPublic.from_user(user))

@auth_v1.put("/me")
def update_me_v1(payload:UpdateProfileRequest,db:Session=Depends(get_db),user:models.User=Depends(get_current_user)):
    return _user_json(update_me_impl(payload,db,user))

@auth_v1.delete("/me")
def delete_me_v1(payload:DeleteAccountRequest|None=Body(default=None),db:Session=Depends(get_db),user:models.User=Depends(get_current_user)):
    return delete_me_impl(payload,db,user)

@auth_v1.post("/change-password")
def change_password_v1(payload:ChangePasswordRequest,db:Session=Depends(get_db),user:models.User=Depends(get_current_user)):
    return change_password_impl(payload,db,user)

@auth_v1.post("/forgot-password")
def forgot_password_v1(payload:ForgotPasswordRequest,request:Request,db:Session=Depends(get_db)):
    return forgot_password_impl(payload,request,db)

@auth_v1.post("/verify-reset-otp")
def verify_reset_otp_v1(payload:VerifyResetOtpRequest,request:Request,db:Session=Depends(get_db)):
    return verify_reset_otp_impl(payload,request,db)

@auth_v1.post("/reset-password")
def reset_password_v1(payload:ResetPasswordRequest,db:Session=Depends(get_db)):
    return reset_password_impl(payload,db)

app.include_router(auth_v1,prefix="/api/v1/auth",tags=["Authentication v1"])

@app.get("/",tags=["Health Check"])
def root():
    return {"message":"Chào mừng đến với TripWise AI Backend!"}

@app.get("/health",tags=["Health Check"])
def health_check():
    ok=check_db_connection()
    return {"status":"healthy" if ok else "error","database_connected":ok}
