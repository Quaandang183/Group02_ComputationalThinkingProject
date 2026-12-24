"""Phase 4 Real Chrome Browser (CDP) + Isolated SQLite FastAPI End-to-End UI Verification.

Tests viewports 360x800, 390x844, 412x915 against production Vite build (frontend/dist)
and real FastAPI + SQLite routes with offline Weather & Maps stubs (zero external network).
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import websockets

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

CHROME_CANDIDATES = [
    os.environ.get("CHROME_PATH", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_browser_binary() -> str:
    for cand in CHROME_CANDIDATES:
        if cand and Path(cand).is_file():
            return cand
    raise RuntimeError("No Chrome/Edge binary found on system")


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class CdpSession:
    def __init__(self, ws):
        self.ws = ws
        self._msg_id = 0
        self.exceptions: list[str] = []
        self.console_errors: list[str] = []

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._msg_id += 1
        target_id = self._msg_id
        await self.ws.send(json.dumps({"id": target_id, "method": method, "params": params or {}}))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=20.0)
            msg = json.loads(raw)
            if "method" in msg:
                ev = msg["method"]
                p = msg.get("params", {})
                if ev == "Runtime.exceptionThrown":
                    desc = p.get("exceptionDetails", {}).get("text", "Runtime exception")
                    exc_obj = p.get("exceptionDetails", {}).get("exception", {})
                    detail = exc_obj.get("description") or desc
                    self.exceptions.append(str(detail))
                elif ev == "Runtime.consoleAPICalled" and p.get("type") == "error":
                    args_txt = " ".join(str(a.get("value") or a.get("description") or "") for a in p.get("args", []))
                    if "favicon.ico" not in args_txt:
                        self.console_errors.append(args_txt)
                continue
            if msg.get("id") == target_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    async def set_viewport(self, width: int, height: int):
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 2, "mobile": True},
        )

    async def goto(self, url: str):
        await self.send("Page.navigate", {"url": url})
        await asyncio.sleep(0.35)
        await self.wait_for("document.readyState === 'complete'")

    async def eval(self, expression: str) -> Any:
        res = await self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS eval error in `{expression}`: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def wait_for(self, js_predicate: str, timeout: float = 10.0) -> Any:
        deadline = time.monotonic() + timeout
        last_val = None
        while time.monotonic() < deadline:
            try:
                last_val = await self.eval(js_predicate)
                if last_val:
                    return last_val
            except Exception:
                pass
            await asyncio.sleep(0.15)
        raise TimeoutError(f"Timed out waiting for JS condition: {js_predicate} (last={last_val!r})")

    async def screenshot(self, dest_path: Path):
        res = await self.send("Page.captureScreenshot", {"format": "png"})
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(base64.b64decode(res["data"]))


def setup_isolated_backend_app(sqlite_path: Path):
    os.environ["DATABASE_URL"] = f"sqlite:///{sqlite_path.as_posix()}"
    os.environ["APP_ENV"] = "development"

    from fastapi.staticfiles import StaticFiles
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    import main as app_main
    from app.api import trip_routes
    from app.core.config import settings
    from app.core.security import create_access_token, get_password_hash
    from app.database import connection as db_connection
    from app.database import queries as q
    from app.database.connection import Base, get_db
    from app.database.models import Itinerary, Notification, Place, Trip, User

    settings.GOOGLE_MAPS_API_KEY = ""
    settings.TOMTOM_API_KEY = ""
    settings.GEMINI_API_KEY = ""
    settings.OPENWEATHER_API_KEY = ""

    eng = create_engine(
        f"sqlite:///{sqlite_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(eng, "connect")
    def _fk_pragma(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    Base.metadata.create_all(bind=eng)
    app_main.engine = eng
    db_connection.engine = eng
    db_connection.SessionLocal = SessionFactory

    weather_state = {"rain": False}
    api_traces: list[dict[str, Any]] = []

    async def stub_route(origin, destination, mode="driving"):
        return {
            "distance_km": 2.3,
            "duration_mins": 9,
            "travel_time_mins": 9,
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
            "source": "tomtom_routes",
        }

    async def stub_forecast(lat, lng, s_date, e_date):
        out = []
        cur = s_date
        idx = 0
        while cur <= e_date:
            pop = (82.0 + idx * 3.0) if weather_state["rain"] else 15.0
            out.append(
                {
                    "date": cur.isoformat(),
                    "available": True,
                    "rain_probability_percent": pop,
                    "rain_samples": [
                        {"time": "09:00", "percent": pop},
                        {"time": "15:00", "percent": pop},
                    ],
                    "min_temperature_c": 17.5,
                    "max_temperature_c": 24.0,
                    "summary": "mưa rào" if weather_state["rain"] else "nắng đẹp",
                }
            )
            cur += timedelta(days=1)
            idx += 1
        return out

    trip_routes.get_route = stub_route
    trip_routes.get_daily_forecast = stub_forecast

    start_d = date.today() + timedelta(days=2)
    end_d = start_d + timedelta(days=2)

    with SessionFactory() as db:
        user = User(email="qa-ui@example.com", full_name="Linh Nguyễn", hashed_password=get_password_hash("TestPass123!"))
        db.add(user)
        db.flush()
        catalog = [
            Place(id="dl_out_1", name="Đồi chè Cầu Đất", city="Đà Lạt", category="Nature", address="Cầu Đất, Đà Lạt", latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00", ticket_price=0.0, is_indoor=False, verification_status="verified"),
            Place(id="dl_out_2", name="Vườn hoa Thành phố", city="Đà Lạt", category="Nature", address="Trần Quốc Toản, Đà Lạt", latitude=11.948, longitude=108.450, open_time="07:30", close_time="18:30", ticket_price=50000.0, is_indoor=False, verification_status="verified"),
            Place(id="dl_out_3", name="Quảng trường Lâm Viên", city="Đà Lạt", category="Attraction", address="Trần Quốc Toản, Đà Lạt", latitude=11.941, longitude=108.445, open_time="06:00", close_time="22:00", ticket_price=0.0, is_indoor=False, verification_status="verified"),
            Place(id="dl_in_1", name="Bảo tàng Lâm Đồng", city="Đà Lạt", category="Culture", address="4 Hùng Vương, Đà Lạt", latitude=11.943, longitude=108.454, open_time="07:30", close_time="17:30", ticket_price=40000.0, is_indoor=True, verification_status="verified"),
            Place(id="dl_in_2", name="Dinh III Bảo Đại", city="Đà Lạt", category="Culture", address="1 Triệu Việt Vương, Đà Lạt", latitude=11.931, longitude=108.429, open_time="07:00", close_time="17:30", ticket_price=40000.0, is_indoor=True, verification_status="verified"),
            Place(id="dl_cafe_add", name="Tiệm Cà Phê Túi Mơ To", city="Đà Lạt", category="Cà phê", address="Hẻm 31 Sào Nam, Đà Lạt", latitude=11.944, longitude=108.462, open_time="07:30", close_time="21:30", ticket_price=65000.0, is_indoor=True, verification_status="verified"),
            Place(id="dl_domaine", name="Nhà thờ Domaine de Marie", city="Đà Lạt", category="Culture", address="1 Ngô Quyền, Đà Lạt", latitude=11.947, longitude=108.428, open_time="07:30", close_time="19:30", ticket_price=0.0, is_indoor=True, verification_status="verified"),
            Place(id="ha_1", name="Chùa Cầu Hội An", city="Hội An", category="Culture", address="Nguyễn Thị Minh Khai, Hội An", latitude=15.877, longitude=108.326, open_time="07:00", close_time="21:00", ticket_price=80000.0, is_indoor=True, verification_status="verified"),
            Place(id="ha_2", name="Hội quán Phúc Kiến", city="Hội An", category="Culture", address="46 Trần Phú, Hội An", latitude=15.878, longitude=108.331, open_time="07:00", close_time="21:00", ticket_price=80000.0, is_indoor=True, verification_status="verified"),
        ]
        for p in catalog:
            db.add(p)
        db.flush()

        trip_a = q.create_trip(
            db,
            owner_id=user.id,
            title="Đà Lạt Sương Mù 3N2Đ",
            destination_city="Đà Lạt",
            start_date=datetime.combine(start_d, dt_time.min),
            end_date=datetime.combine(end_d, dt_time.min),
            total_budget=6_000_000.0,
        )
        trip_a.status = "ACTIVE"
        trip_a.budget_breakdown = {"_party_size": 2, "_revision": 1}
        trip_a.checklist_items = [
            {"checklist_id": "chk_umbrella", "label": "Ô/áo mưa gấp gọn", "category": "Thời tiết", "checked": False, "is_custom": False}
        ]
        for d_num, pid in [(1, "dl_out_1"), (2, "dl_out_2"), (3, "dl_out_3")]:
            db.add(
                Itinerary(
                    trip_id=trip_a.id,
                    place_id=pid,
                    day_number=d_num,
                    order_index=0,
                    start_time="09:00",
                    end_time="10:30",
                    status="PENDING",
                    ai_reason="Điểm tham quan ban đầu.",
                    estimated_cost=100000.0 if pid == "dl_out_2" else 0.0,
                )
            )

        trip_b = q.create_trip(
            db,
            owner_id=user.id,
            title="Hội An Phố Cổ 2N1Đ",
            destination_city="Hội An",
            start_date=datetime.combine(start_d + timedelta(days=10), dt_time.min),
            end_date=datetime.combine(start_d + timedelta(days=11), dt_time.min),
            total_budget=4_000_000.0,
        )
        trip_b.status = "ACTIVE"
        trip_b.budget_breakdown = {"_party_size": 2, "_revision": 1}
        for d_num, ha_pid in [(1, "ha_1"), (2, "ha_2")]:
            db.add(
                Itinerary(
                    trip_id=trip_b.id,
                    place_id=ha_pid,
                    day_number=d_num,
                    order_index=0,
                    start_time="09:00",
                    end_time="10:30",
                    status="PENDING",
                    ai_reason="Phố cổ.",
                    estimated_cost=160000.0,
                )
            )
        db.commit()
        token = create_access_token({"sub": user.id})
        seeded = {
            "user_id": user.id,
            "full_name": user.full_name,
            "email": user.email,
            "token": token,
            "trip_a_id": trip_a.id,
            "trip_b_id": trip_b.id,
        }

    app = app_main.app

    def _override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db

    if not any(getattr(r, "name", "") == "dist_static" for r in app.routes):
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="dist_static")

    return app, seeded, weather_state, api_traces


async def run_chrome_checks(base_url: str, seeded: dict, weather_state: dict, out_dir: Path) -> dict:
    chrome_bin = find_browser_binary()
    cdp_port = get_free_port()
    profile_dir = Path(tempfile.mkdtemp(prefix="tripwise_chrome_cdp_"))
    proc = subprocess.Popen(
        [
            chrome_bin,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile_dir}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    report: dict[str, Any] = {"viewports": {}, "flows": {}}
    try:
        ws_url = None
        async with httpx.AsyncClient() as http_c:
            for _ in range(40):
                try:
                    targets = (await http_c.get(f"http://127.0.0.1:{cdp_port}/json/list")).json()
                    page_target = next((t for t in targets if t.get("type") == "page"), None)
                    if page_target:
                        ws_url = page_target["webSocketDebuggerUrl"]
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Failed to connect to Chrome CDP endpoint")

        async with websockets.connect(ws_url, max_size=32 * 1024 * 1024) as ws:
            cdp = CdpSession(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.send("DOM.enable")

            init_storage_js = f"""
              localStorage.setItem('tripwise_use_mock_api', 'false');
              localStorage.setItem('tripwise_api_base_url', {json.dumps(base_url)});
              localStorage.setItem('tripwise_token', {json.dumps(seeded['token'])});
              localStorage.setItem('tripwise_user', JSON.stringify({{
                user_id: {json.dumps(seeded['user_id'])},
                full_name: {json.dumps(seeded['full_name'])},
                email: {json.dumps(seeded['email'])}
              }}));
            """
            await cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": init_storage_js})

            trip_a = seeded["trip_a_id"]
            trip_b = seeded["trip_b_id"]
            itin_day2_url = f"{base_url}/src/screens/trip/itinerary.html?trip_id={trip_a}&day=2"

            # 1. Sunny mode across all 3 mandatory viewports: 360x800, 390x844, 412x915
            weather_state["rain"] = False
            for vw, vh in [(360, 800), (390, 844), (412, 915)]:
                await cdp.set_viewport(vw, vh)
                await cdp.goto(itin_day2_url)
                await cdp.wait_for(
                    "document.querySelector('#itineraryTimelineContainer')?.innerText.includes('Vườn hoa Thành phố')"
                )
                metrics = await cdp.eval(
                    """(() => {
                      const editBtn = document.getElementById('btnEditItinerary');
                      const aiBox = document.getElementById('aiReplanningBox');
                      const fab = document.getElementById('btnOpenTripAssistant');
                      const dock = document.querySelector('.bottom-dock-nav') || document.querySelector('app-bottom-bar');
                      const r = editBtn ? editBtn.getBoundingClientRect() : null;
                      const cx = r ? r.left + r.width / 2 : -1;
                      const cy = r ? r.top + r.height / 2 : -1;
                      const topHit = (r && r.width > 0) ? document.elementFromPoint(cx, cy) : null;
                      const hitOk = Boolean(topHit && (topHit === editBtn || editBtn.contains(topHit)));
                      const fabR = fab ? fab.getBoundingClientRect() : null;
                      const dockR = dock ? dock.getBoundingClientRect() : null;
                      const overlaps = (a, b) => a && b && a.width > 0 && b.width > 0 && !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
                      return {
                        innerWidth: window.innerWidth,
                        scrollWidth: document.documentElement.scrollWidth,
                        noHorizontalOverflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
                        editVisible: Boolean(r && r.width >= 20 && r.height >= 20 && getComputedStyle(editBtn).display !== 'none'),
                        editClickable: hitOk,
                        notCoveredByFab: !overlaps(r, fabR),
                        notCoveredByBottomNav: !overlaps(r, dockR),
                        aiBoxHiddenWhenSunny: getComputedStyle(aiBox).display === 'none',
                        realApiMode: localStorage.getItem('tripwise_use_mock_api') === 'false',
                        activeDayPillText: document.querySelector('.date-pill-item.active')?.innerText?.trim() || ''
                      };
                    })()"""
                )
                assert metrics["noHorizontalOverflow"], f"Horizontal overflow at {vw}x{vh}: {metrics}"
                assert metrics["editVisible"] and metrics["editClickable"], f"Edit button not clickable at {vw}x{vh}: {metrics}"
                assert metrics["notCoveredByFab"] and metrics["notCoveredByBottomNav"], f"Edit button covered at {vw}x{vh}: {metrics}"
                assert metrics["aiBoxHiddenWhenSunny"], f"Rain box should be hidden when sunny at {vw}x{vh}"
                assert metrics["realApiMode"], "Must run in Real API Mode"
                await cdp.screenshot(out_dir / f"sunny_{vw}x{vh}.png")
                report["viewports"][f"{vw}x{vh}"] = metrics

            # 2. 3-day Rainy mode: preview modal, scroll & close, sequential Day 2 -> Day 1 apply
            weather_state["rain"] = True
            await cdp.set_viewport(360, 800)
            await cdp.goto(itin_day2_url)
            await cdp.wait_for("getComputedStyle(document.getElementById('aiReplanningBox')).display !== 'none'")
            await cdp.eval("document.getElementById('btnAiPillGreen').click()")
            await cdp.wait_for("document.getElementById('rainDialog')?.open === true")
            modal_360 = await cdp.eval(
                """(() => {
                  const dlg = document.getElementById('rainDialog');
                  return {
                    open: dlg.open,
                    sections: dlg.querySelectorAll('section').length,
                    editStillVisible: document.getElementById('btnEditItinerary').getBoundingClientRect().width > 0,
                    noOverflow: document.documentElement.scrollWidth <= window.innerWidth + 1,
                    staysOnItinerary: location.pathname.endsWith('/itinerary.html')
                  };
                })()"""
            )
            assert modal_360["open"] and modal_360["sections"] == 3 and modal_360["staysOnItinerary"] and modal_360["noOverflow"]
            await cdp.screenshot(out_dir / "rain_modal_360x800.png")

            await cdp.set_viewport(390, 844)
            await cdp.screenshot(out_dir / "rain_modal_390x844.png")
            # Test modal close
            await cdp.eval("document.getElementById('rainClose').click()")
            await cdp.wait_for("document.getElementById('rainDialog').open === false")

            # Re-open modal and apply Day 2, then immediately apply Day 1 in-place (D16)
            await cdp.eval("document.getElementById('btnAiPillGreen').click()")
            await cdp.wait_for("document.getElementById('rainDialog').open === true")
            await cdp.eval("document.querySelector('#rainBody .btn-rain-apply').click()")
            await cdp.wait_for(
                "!document.querySelector('#itineraryTimelineContainer')?.innerText.includes('Vườn hoa Thành phố')"
            )
            await cdp.wait_for("document.querySelectorAll('#rainBody section').length === 2")
            # Apply second remaining rainy day right away with fresh revision!
            await cdp.eval("document.querySelector('#rainBody .btn-rain-apply').click()")
            await cdp.wait_for("document.querySelectorAll('#rainBody section').length === 1")
            await cdp.eval("document.getElementById('rainClose').click()")
            report["flows"]["rain_replan_sequential"] = "PASSED"

            # 3. Independent Edit Button -> Day 2 Edit Plan -> Explore -> Add Place -> Save -> Reload (C05-C07, B01-B03)
            await cdp.goto(itin_day2_url)
            await cdp.wait_for(
                "document.querySelector('#itineraryTimelineContainer .timeline-card-main') !== null"
            )
            await cdp.eval("document.getElementById('btnEditItinerary').click()")
            await cdp.wait_for("location.pathname.endsWith('/edit_plan.html')")
            await cdp.wait_for("document.querySelector('.manual-day-pill.active')?.innerText.includes('Ngày 2')")
            edit_check = await cdp.eval(
                """({
                  url: location.href,
                  activeDayText: document.querySelector('.manual-day-pill.active')?.innerText || '',
                  noOverflow: document.documentElement.scrollWidth <= window.innerWidth + 1
                })"""
            )
            assert "day=2" in edit_check["url"] and "Ngày 2" in edit_check["activeDayText"] and edit_check["noOverflow"]
            await cdp.screenshot(out_dir / "edit_plan_day2_390x844.png")

            await cdp.eval("document.getElementById('btnAddStop').click()")
            await cdp.wait_for("location.pathname.endsWith('/suggestion.html')")
            await cdp.wait_for("document.querySelectorAll('.btn-explore-quick-add').length > 0")
            await cdp.eval(
                """(() => {
                  const cards = Array.from(document.querySelectorAll('.explore-place-card'));
                  const target = cards.find(c => c.innerText.includes('Domaine de Marie')) || cards[0];
                  target.querySelector('.btn-explore-quick-add').click();
                })()"""
            )
            await cdp.wait_for("location.pathname.endsWith('/edit_plan.html')")
            await cdp.wait_for("document.getElementById('manualStopsList')?.innerText.includes('Domaine de Marie')")

            # Click Save (no pending unsaved changes left -> returns cleanly to itinerary Day 2)
            await cdp.eval("document.getElementById('btnManualSubmit').click()")
            await cdp.wait_for("location.pathname.endsWith('/itinerary.html')")
            await cdp.wait_for("document.getElementById('itineraryTimelineContainer')?.innerText.includes('Domaine de Marie')")

            # Full page reload confirms SQLite persistence on Day 2 (B03)
            await cdp.send("Page.reload", {"ignoreCache": True})
            await cdp.wait_for("document.getElementById('itineraryTimelineContainer')?.innerText.includes('Domaine de Marie')")
            await cdp.screenshot(out_dir / "itinerary_day2_saved_reload_390x844.png")
            report["flows"]["manual_add_and_reload_day2"] = "PASSED"

            # 4. Switch trip to Trip B (Hội An) -> verifies link & URL do not keep stale trip_id (C08)
            await cdp.goto(f"{base_url}/src/screens/trip/itinerary.html?trip_id={trip_b}&day=1")
            await cdp.wait_for("document.getElementById('itineraryTimelineContainer')?.innerText.includes('Chùa Cầu Hội An')")
            switch_check = await cdp.eval(
                """({
                  editHref: document.getElementById('btnEditItinerary')?.dataset?.editHref || '',
                  mapHref: document.querySelector('.timeline-directions-link')?.getAttribute('href') || ''
                })"""
            )
            assert trip_b in switch_check["editHref"] and trip_a not in switch_check["editHref"]
            assert trip_b in switch_check["mapHref"] and trip_a not in switch_check["mapHref"]
            report["flows"]["trip_switch_context_isolation"] = "PASSED"

            assert not cdp.exceptions, f"Uncaught page exceptions: {cdp.exceptions}"
            assert not cdp.console_errors, f"Console errors: {cdp.console_errors}"
            report["console_clean"] = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(profile_dir, ignore_errors=True)
    return report


def main():
    if not FRONTEND_DIST.is_dir():
        raise RuntimeError(f"frontend/dist not found at {FRONTEND_DIST}; run `npm run build` first.")

    out_dir = Path(os.environ.get("TRIPWISE_UI_EVIDENCE_DIR", REPO_ROOT / "test-ui-evidence"))
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_db_dir = Path(tempfile.mkdtemp(prefix="tripwise_e2e_db_"))
    sqlite_file = tmp_db_dir / "e2e.sqlite3"

    try:
        app, seeded, weather_state, api_traces = setup_isolated_backend_app(sqlite_file)
        port = get_free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        base_url = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                r = httpx.get(f"{base_url}/index.html", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.15)

        ui_report = asyncio.run(run_chrome_checks(base_url, seeded, weather_state, out_dir))

        # Capture sanitized JSON request/response samples directly from live isolated server
        auth_h = {"Authorization": f"Bearer {seeded['token']}"}
        trip_a_id = seeded["trip_a_id"]
        weather_state["rain"] = True
        r_detail = httpx.get(f"{base_url}/api/v1/trips/{trip_a_id}", headers=auth_h, timeout=5.0)
        r_rain = httpx.get(f"{base_url}/api/v1/trips/{trip_a_id}/rain-options", headers=auth_h, timeout=5.0)
        api_traces.extend(
            [
                {
                    "scenario": "GET trip detail after browser E2E edits",
                    "method": "GET",
                    "path": f"/api/v1/trips/{trip_a_id}",
                    "request_headers": {"Authorization": "Bearer <REDACTED_JWT>"},
                    "status_code": r_detail.status_code,
                    "response_body": r_detail.json(),
                },
                {
                    "scenario": "GET rain-options per-day weather replanning preview",
                    "method": "GET",
                    "path": f"/api/v1/trips/{trip_a_id}/rain-options",
                    "request_headers": {"Authorization": "Bearer <REDACTED_JWT>"},
                    "status_code": r_rain.status_code,
                    "response_body": r_rain.json(),
                },
            ]
        )
        # Also capture stale revision 409 CONCURRENT_MODIFICATION sample
        detail_json = r_detail.json()
        stale_put_body = {
            "expected_revision": max(1, detail_json["revision"] - 1),
            "days": [
                {
                    "day_number": d["day_number"],
                    "items": [
                        {"item_id": it["item_id"], "place_id": it["place_id"], "start_time": it["start_time"], "end_time": it["end_time"]}
                        for it in d["items"]
                    ],
                }
                for d in detail_json["days"]
            ],
        }
        r_conflict = httpx.put(
            f"{base_url}/api/v1/trips/{trip_a_id}/manual-edit",
            headers=auth_h,
            json=stale_put_body,
            timeout=5.0,
        )
        api_traces.append(
            {
                "scenario": "PUT manual-edit with stale expected_revision -> HTTP 409 CONCURRENT_MODIFICATION",
                "method": "PUT",
                "path": f"/api/v1/trips/{trip_a_id}/manual-edit",
                "request_headers": {"Authorization": "Bearer <REDACTED_JWT>"},
                "request_body": stale_put_body,
                "status_code": r_conflict.status_code,
                "response_body": r_conflict.json(),
            }
        )

        server.should_exit = True
        thread.join(timeout=5)

        (out_dir / "ui_verification_report.json").write_text(
            json.dumps(ui_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "sanitized_api_traces.json").write_text(
            json.dumps(api_traces, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("PHASE 4 CHROME UI E2E VERIFICATION PASSED:", json.dumps(ui_report, ensure_ascii=False))
    finally:
        shutil.rmtree(tmp_db_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
