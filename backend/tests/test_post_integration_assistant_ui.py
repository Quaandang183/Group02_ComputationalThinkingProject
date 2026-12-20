"""Offline regression tests for BUG-09 structured assistant checklist formatting."""
from __future__ import annotations

import asyncio

from app.modules.planning.assistant_service import answer_trip_question


def test_bug09_checklist_response_groups_items_with_headings_and_exact_count():
    items = [
        {"trip_id": "t1", "checklist_id": "c1", "label": "Đặt vé xe khách chiều đi", "category": "Di chuyển", "checked": False},
        {"trip_id": "t1", "checklist_id": "c2", "label": "Xác nhận phòng lưu trú", "category": "Lưu trú", "checked": False},
        {"trip_id": "t1", "checklist_id": "c3", "label": "Mang CCCD bản chính", "category": "Giấy tờ", "checked": False},
        {"trip_id": "t1", "checklist_id": "c4", "label": "Áo khoác ấm buổi tối", "category": "Trang phục", "checked": False},
        {"trip_id": "t1", "checklist_id": "c5", "label": "Sạc dự phòng điện thoại", "category": "Vật dụng", "checked": False},
        {"trip_id": "t1", "checklist_id": "c6", "label": "Đã xong trước đó", "category": "Khác", "checked": True},
    ]

    async def load_snapshot(trip_id: str, user_id: str):
        return {"trip_id": trip_id, "checklist": items}

    res = asyncio.run(answer_trip_question("t1", "u1", "Checklist còn thiếu gì?", load_snapshot))
    assert "5 việc chưa xong" in res.answer
    assert "**Đặt chỗ & Di chuyển (2)**" in res.answer
    assert "**Giấy tờ & Thanh toán (1)**" in res.answer
    assert "**Trang phục & Thời tiết (1)**" in res.answer
    assert "**Vật dụng & Sức khỏe (1)**" in res.answer
    assert "- Đặt vé xe khách chiều đi" in res.answer
    assert "Đã xong trước đó" not in res.answer
    assert len(res.reminders) == 5
    # Must NOT concatenate all items into a single comma-separated run-on paragraph
    assert ", " not in res.answer.splitlines()[0]
