from datetime import date
from unittest import IsolatedAsyncioTestCase

from app.modules.planning.assistant_service import answer_trip_question
from app.modules.planning.feasibility_checker import (
    check_plan_feasibility, propose_delayed_schedule,
)

PLACE = dict(id="p", name="Bảo tàng", category="museum", is_indoor=True,
             open_time="06:00", close_time="23:30", ticket_price=0,
             verification_status="verified")


class TestPR33(IsolatedAsyncioTestCase):
    async def ask(self, question, label="Vé xe"):
        async def load(trip_id, user_id):
            self.assertEqual((trip_id, user_id), ("t", "u"))
            return {"trip_id": "t",
                    "bookings": [{"label": label, "status": "confirmed"}],
                    "notices": [{"message": "Mưa"}]}
        result = await answer_trip_question("t", "u", question, load)
        return result.answer.lower()

    async def test_mua_ve(self):
        answer = await self.ask("Mua vé chưa?")
        self.assertNotIn("mưa", answer)
        self.assertIn("đã xác nhận", answer)

    async def test_reordered(self):
        self.assertIn("đã xác nhận", await self.ask("Vé xe đã đặt chưa?"))

    async def test_flight_status(self):
        answer = await self.ask("Đặt vé chuyến bay chưa?", "Vé máy bay")
        self.assertIn("đã xác nhận", answer)

    async def test_existing_booking_question(self):
        self.assertIn("đã xác nhận", await self.ask("Đã đặt vé xe chưa?"))

    async def test_duplicate_museum(self):
        stop = dict(place_id="p", start_time="09:00", end_time="10:00")
        result = await check_plan_feasibility(
            [[stop], [stop.copy()]], {"p": PLACE}, start_date=date(2026, 12, 18),
            total_budget=100000, party_size=1)
        self.assertFalse(result.feasible)
        self.assertTrue(result.issues)

    async def test_late_consistency(self):
        row = dict(id="a", day_number=1, order_index=1, place_id="p",
                   start_time="21:15", end_time="22:15", status="PENDING")
        updates, warnings = propose_delayed_schedule(
            [row], "a", 21 * 60 + 20, {"p": PLACE}, daily_end="23:00")
        self.assertTrue(updates, warnings)
        self.assertEqual(updates[0]["end_time"], "22:20")

    async def test_boundary_24(self):
        row = dict(id="a", day_number=1, order_index=1, place_id="p",
                   start_time="21:15", end_time="22:15", status="PENDING")
        updates, warnings = propose_delayed_schedule(
            [row], "a", 21 * 60 + 20, {"p": PLACE}, daily_end="24:00")
        self.assertTrue(updates, warnings)
        self.assertEqual(updates[0]["end_time"], "22:20")

    async def test_booking_target_and_ambiguity(self):
        async def load(*args):
            return {"trip_id": "t", "bookings": [
                {"label": "Vé xe", "kind": "bus", "status": "confirmed"},
                {"label": "Phòng", "kind": "lodging", "status": "pending"},
                {"label": "Vé máy bay", "kind": "flight", "status": "cancelled"},
            ], "notices": [{"type": "TRAFFIC_ALERT", "message": "Đường đang kẹt."}],
                "days": [{"date": "2026-12-18", "items": [{"place_name": "Bảo tàng"}]}]}
        async def ask(question):
            return (await answer_trip_question("t", "u", question, load, today=date(2026, 12, 18))).answer
        self.assertIn("đã xác nhận", await ask("Ve xe da dat chua?"))
        self.assertIn("đã hủy", await ask("Đặt vé chuyến bay chưa?"))
        self.assertIn("đang chờ", await ask("Phòng đã đặt chưa?"))
        self.assertIn("Bạn muốn xem", await ask("Mua vé chưa?"))
        self.assertIn("chưa có", await ask("Giá phòng bao nhiêu?"))
        self.assertIn("Chưa có dữ liệu cảnh báo thời tiết", await ask("Hôm nay có mưa không?"))
        self.assertIn("Bảo tàng", await ask("Trên lịch hôm nay có gì?"))

    async def test_lodging_repeat_and_same_day_duplicate(self):
        stop = dict(place_id="p", start_time="09:00", end_time="10:00")
        same_day = {**stop, "start_time": "11:00", "end_time": "12:00"}
        async def check(days, place):
            return await check_plan_feasibility(
                days, {"p": place}, start_date=date(2026, 12, 18), total_budget=1000, party_size=1)
        self.assertTrue((await check([[stop], [stop]], {**PLACE, "category": "hotel"})).feasible)
        self.assertFalse((await check([[stop, same_day]], {**PLACE, "category": "hotel"})).feasible)
        self.assertFalse((await check([[stop], [stop]], {**PLACE, "repeatable_across_days": True})).feasible)

    async def test_delay_uses_actual_day_window_and_rejects_partial_write(self):
        row = dict(id="a", day_number=2, order_index=1, place_id="p", start_time="21:15",
                   end_time="22:15", status="PENDING")
        second = {**row, "id": "b", "order_index": 2, "start_time": "22:25", "end_time": "23:00"}
        rows = [row, second]
        bounds = {1: [(0, 1440)], 2: [(20 * 60, 23 * 60), (23 * 60 + 10, 1440)]}
        self.assertTrue(propose_delayed_schedule([row], "a", 21 * 60 + 20, {"p": PLACE})[0])
        updates, warnings = propose_delayed_schedule(rows, "a", 21 * 60 + 20, {"p": PLACE}, windows_by_day=bounds)
        self.assertEqual(updates, [])
        self.assertIn("khung rảnh", warnings[0])
        updates, warnings = propose_delayed_schedule(rows, "a", 21 * 60 + 20, {"p": PLACE}, {"b"})
        self.assertEqual(updates, [])
        self.assertIn("check-in", warnings[0])
        self.assertEqual(row["start_time"], "21:15")
