"""Unit & service tests for BE-03 transportation, accommodation, bookings, budget & checklist.

Covers L04, L05, L06, L07, L08, L09, L10, L11, L12, L13, L14, L15,
L20, L21, L22, L31, L32, L33, L34, L35, L39, L40.
"""
from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.planning.assistant_service import answer_trip_question
from app.modules.planning.logistics_service import (
    build_assistant_bookings_snapshot,
    build_logistics_fixed_events,
    compute_trip_budget_summary,
    merge_checklist_items,
    merge_schedule_fixed_events,
    normalize_accommodations,
    normalize_transport_legs,
    recommend_accommodations,
    update_single_booking_status,
)
from app.modules.planning.schedule_constraints import resolve_trip_schedule


def test_l04_overnight_bus_syncs_with_be02_schedule_across_two_days():
    """L04: Overnight bus 22:00 -> 06:00 next day produces valid BE-02 fixed_events and activity_windows."""
    legs = normalize_transport_legs(
        [
            {
                "transport_id": "bus-out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "departure_location": "Bến xe Miền Đông",
                "arrival_location": "Bến xe Đà Lạt",
                "meeting_location": "Cổng số 2",
                "meeting_at": "2027-01-10T21:00:00+07:00",
                "departure_at": "2027-01-10T22:00:00+07:00",
                "arrival_at": "2027-01-11T06:00:00+07:00",
                "passenger_count": 4,
            }
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    events = build_logistics_fixed_events(legs, [], start_date=date(2027, 1, 10), end_date=date(2027, 1, 12))
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        origin_city="TP.HCM",
        fixed_events=events,
    )
    assert schedule.transport_only_days == (1,)
    assert schedule.day_activity_windows(1) == []
    assert schedule.day_activity_windows(2) == [{"start_time": "06:00", "end_time": "24:00"}]
    assert [e["event_id"] for e in events] == ["logi:meeting:bus-out", "logi:transport:bus-out"]


def test_l05_meeting_after_departure_rejected():
    """L05: meeting_at later than departure_at raises ValueError."""
    with pytest.raises(ValueError, match="tập trung"):
        normalize_transport_legs(
            [
                {
                    "transport_id": "bad-meet",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "meeting_at": "2027-01-10T22:30:00+07:00",
                    "departure_at": "2027-01-10T22:00:00+07:00",
                    "arrival_at": "2027-01-11T06:00:00+07:00",
                }
            ],
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            default_party_size=2,
        )


def test_l06_arrival_before_or_equal_departure_rejected():
    """L06: arrival_at <= departure_at raises ValueError."""
    with pytest.raises(ValueError, match="khởi hành"):
        normalize_transport_legs(
            [
                {
                    "transport_id": "bad-arr",
                    "direction": "OUTBOUND",
                    "transport_mode": "FLIGHT",
                    "departure_at": "2027-01-10T10:00:00+07:00",
                    "arrival_at": "2027-01-10T09:00:00+07:00",
                }
            ],
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            default_party_size=2,
        )


def test_l07_l08_l09_transport_price_null_vs_zero_vs_per_passenger():
    """L07/L08/L09: Unknown price stays None, 0 is free (not unknown), price * passenger_count uses Decimal."""
    legs = normalize_transport_legs(
        [
            {"transport_id": "t-null", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "price_per_person": None},
            {"transport_id": "t-free", "direction": "RETURN", "transport_mode": "PRIVATE_CAR", "passenger_count": 4, "price_per_person": 0},
            {"transport_id": "t-paid", "direction": "OUTBOUND", "transport_mode": "FLIGHT", "passenger_count": 4, "price_per_person": 300000},
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    assert legs[0]["price_per_person"] is None and legs[0]["total_cost"] is None
    assert legs[1]["price_per_person"] == "0.00" and legs[1]["total_cost"] == "0.00"
    assert legs[2]["price_per_person"] == "300000.00" and legs[2]["total_cost"] == "1200000.00"


def test_l10_l11_accommodation_cost_per_room_per_night_never_multiplied_by_guests():
    """L10/L11: 2 rooms * 2 nights * 500,000 = 2,000,000 regardless of guest_count=4."""
    stays = normalize_accommodations(
        [
            {
                "accommodation_id": "stay-1",
                "accommodation_type": "HOMESTAY",
                "name": "Homestay Rừng Thông",
                "checkin_at": "2027-01-10T14:00:00+07:00",
                "checkout_at": "2027-01-12T12:00:00+07:00",
                "room_count": 2,
                "guest_count": 4,
                "price_per_room_per_night": 500000,
            }
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    assert stays[0]["nights"] == 2
    assert stays[0]["total_cost"] == "2000000.00"
    # Fixed events must ONLY block check-in and check-out procedures, never the full 46-hour stay.
    events = build_logistics_fixed_events([], stays, start_date=date(2027, 1, 10), end_date=date(2027, 1, 12))
    assert [e["event_type"] for e in events] == ["HOTEL_CHECKIN", "HOTEL_CHECKOUT"]
    schedule = resolve_trip_schedule(start_date=date(2027, 1, 10), end_date=date(2027, 1, 12), fixed_events=events)
    assert schedule.day_activity_windows(2) == [{"start_time": "00:00", "end_time": "24:00"}]


def test_l12_homestay_repeated_across_days_never_double_counted_in_budget():
    """L12: Repeated homestay rows across Day 1 and Day 2 are never counted twice or added on top of accommodation."""
    homestay = SimpleNamespace(id="h1", name="Homestay A", category="homestay", ticket_price=500000.0)
    museum = SimpleNamespace(id="p1", name="Bảo tàng", category="culture", ticket_price=40000.0)
    rows = [
        SimpleNamespace(place_id="h1", estimated_cost=500000.0),
        SimpleNamespace(place_id="p1", estimated_cost=160000.0),
        SimpleNamespace(place_id="h1", estimated_cost=500000.0),
    ]
    stays = normalize_accommodations(
        [
            {
                "accommodation_id": "stay-h1",
                "place_id": "h1",
                "name": "Homestay A",
                "room_count": 1,
                "nights": 2,
                "price_per_room_per_night": 500000,
            }
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
        catalog_places={"h1": homestay},
    )
    summary = compute_trip_budget_summary(
        total_budget=3000000,
        party_size=4,
        itinerary_rows=rows,
        places_by_id={"h1": homestay, "p1": museum},
        logistics={"transportation": [], "accommodations": stays},
    )
    assert summary["known_ticket_total"] == 160000.0
    assert summary["known_accommodation_total"] == 1000000.0
    assert summary["known_estimated_total"] == 1160000.0

    # Even without managed accommodation entry, repeated homestay in itinerary is counted at most once.
    summary_no_logi = compute_trip_budget_summary(
        total_budget=3000000,
        party_size=4,
        itinerary_rows=rows,
        places_by_id={"h1": homestay, "p1": museum},
        logistics={"transportation": [], "accommodations": []},
    )
    assert summary_no_logi["known_ticket_total"] == 660000.0


def test_l13_l14_l15_recommendations_same_city_only_no_fabrication_and_never_confirmed():
    """L13/L14/L15: Recommend max 3 verified stays in destination city only; empty when missing; never auto-CONFIRMED."""
    places = [
        SimpleNamespace(id="dl1", name="Homestay Đà Lạt 1", city="Đà Lạt", category="Stay / Wooden Cabin Homestay", address="ĐL", latitude=11.94, longitude=108.44, rating_score=4.9, verification_status="verified"),
        SimpleNamespace(id="dl2", name="Resort Đà Lạt 2", city="Đà Lạt", category="Stay / Eco Mountain Resort", address="ĐL", latitude=11.95, longitude=108.45, rating_score=4.8, verification_status="verified"),
        SimpleNamespace(id="dl3", name="Villa Đà Lạt 3", city="Đà Lạt", category="Stay / Vintage French Villa", address="ĐL", latitude=11.96, longitude=108.46, rating_score=4.7, verification_status="verified"),
        SimpleNamespace(id="dl4", name="Homestay Đà Lạt 4", city="Đà Lạt", category="Homestay", address="ĐL", latitude=11.99, longitude=108.49, rating_score=4.5, verification_status="verified"),
        SimpleNamespace(id="hn1", name="Khách sạn Hà Nội", city="Hà Nội", category="hotel", address="HN", latitude=21.02, longitude=105.85, rating_score=5.0, verification_status="verified"),
        SimpleNamespace(id="unv", name="Chưa xác minh", city="Đà Lạt", category="hotel", address="ĐL", latitude=11.94, longitude=108.44, rating_score=5.0, verification_status="unverified"),
    ]
    # L13: Same city only, max 3, excludes Hà Nội and unverified.
    recs = recommend_accommodations(places, destination_city="Đà Lạt", limit=3)
    assert len(recs) == 3
    assert all(r["place_id"].startswith("dl") for r in recs)
    assert all(r["selection_state"] == "SUGGESTED" and r["booking_status"] == "NOT_BOOKED" for r in recs)
    assert all(r["price_per_room_per_night"] is None and r["availability_verified"] is False for r in recs)

    # L14: City with no lodging data returns [] without fabricating hotels.
    assert recommend_accommodations(places, destination_city="Phú Quốc", limit=3) == []


def test_l20_l21_l22_checklist_sync_confirmed_cancelled_and_personal_preserved():
    """L20/L21/L22: Confirmed removes booking reminder, cancelled reopens it unchecked, personal items stay intact."""
    existing = [
        {"checklist_id": "chk_1", "label": "Giấy tờ tùy thân", "category": "Chuẩn bị", "checked": True, "source": "SYSTEM"},
        {"checklist_id": "user_item_1", "label": "Thuốc say xe cá nhân", "category": "Cá nhân", "checked": False, "source": "USER"},
    ]
    logistics = {
        "transportation": [
            {"transport_id": "out-1", "direction": "OUTBOUND", "transport_mode": "BUS", "booking_status": "CONFIRMED", "meeting_location": "Bến xe Miền Đông"},
            {"transport_id": "ret-1", "direction": "RETURN", "transport_mode": "FLIGHT", "booking_status": "NOT_BOOKED"},
        ],
        "accommodations": [
            {"accommodation_id": "stay-1", "name": "Homestay Rừng Thông", "booking_status": "NOT_REQUIRED"},
        ],
    }
    merged = merge_checklist_items(existing, logistics=logistics)
    ids = {x["checklist_id"] for x in merged}
    # L20: Confirmed outbound bus and NOT_REQUIRED stay have NO booking task.
    assert "logi_book_transport_out-1" not in ids
    assert "logi_book_stay_stay-1" not in ids
    # Unbooked return flight has booking task + flight docs task.
    assert "logi_book_transport_ret-1" in ids
    assert "logi_docs_flight" in ids
    # L22: Personal item preserved and NEVER auto-marked checked.
    personal = next(x for x in merged if x["checklist_id"] == "user_item_1")
    assert personal["label"] == "Thuốc say xe cá nhân" and personal["checked"] is False

    # L21: Cancelling outbound bus reopens a re-booking task with checked=False.
    cancelled_logi, _ = update_single_booking_status(logistics, "out-1", "CANCELLED")
    merged_cancel = merge_checklist_items(merged, logistics=cancelled_logi)
    rebook = next(x for x in merged_cancel if x["checklist_id"] == "logi_book_transport_out-1")
    assert "đã hủy" in rebook["label"] and rebook["checked"] is False


def test_l31_l32_chatbot_booking_snapshot_compatibility_and_no_sensitive_leak():
    """L31/L32: Booking snapshot works directly with assistant_service.py and leaks zero sensitive data."""
    logistics = {
        "transportation": [
            {
                "transport_id": "out-bus",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "booking_status": "CONFIRMED",
                "notes": "PNR=SECRET999 CCCD=079123456789 VISA=4111-1111",
            },
            {
                "transport_id": "ret-air",
                "direction": "RETURN",
                "transport_mode": "FLIGHT",
                "booking_status": "NOT_BOOKED",
                "notes": "PHONE=0909123456",
            },
        ],
        "accommodations": [
            {
                "accommodation_id": "stay-dl",
                "name": "Homestay Đà Lạt",
                "booking_status": "PENDING",
                "notes": "CCCD=079999888777",
            }
        ],
    }
    snap_bookings = build_assistant_bookings_snapshot(logistics)
    # L32: Sensitive fields never appear anywhere in snapshot.
    dumped = str(snap_bookings)
    for secret in ("SECRET999", "079123456789", "4111", "0909123456", "079999888777"):
        assert secret not in dumped
    assert snap_bookings == {
        "bookings": [
            {"kind": "bus", "label": "Vé xe chiều đi", "status": "confirmed"},
            {"kind": "flight", "label": "Vé máy bay chiều về", "status": "not_booked"},
            {"kind": "lodging", "label": "Homestay Đà Lạt", "status": "pending"},
        ]
    }

    # L31: Feed directly into untouched AI assistant_service.answer_trip_question().
    async def load(trip_id: str, user_id: str):
        return {"trip_id": trip_id, **snap_bookings}

    ans_bus = asyncio.run(answer_trip_question("t1", "u1", "Đã đặt vé xe chưa?", load))
    ans_flight = asyncio.run(answer_trip_question("t1", "u1", "Đặt vé máy bay chưa?", load))
    ans_stay = asyncio.run(answer_trip_question("t1", "u1", "Đặt phòng chưa?", load))
    assert "đã xác nhận" in ans_bus.answer.lower()
    assert "chưa đặt" in ans_flight.answer.lower()
    assert "đang chờ" in ans_stay.answer.lower()


def test_l33_l34_l35_exact_budget_4880000_unknown_costs_and_no_actual_double_count():
    """L33/L34/L35: Exact sample total 4,880,000 (remaining 120,000 on 5M); unknown cost warning; actual expenses separate."""
    legs = normalize_transport_legs(
        [
            {"transport_id": "out", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "price_per_person": 300000},
            {"transport_id": "ret", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "price_per_person": 300000},
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    stays = normalize_accommodations(
        [
            {
                "accommodation_id": "stay-1",
                "name": "Homestay Đà Lạt",
                "room_count": 2,
                "guest_count": 4,
                "nights": 2,
                "price_per_room_per_night": 500000,
            }
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    place = SimpleNamespace(id="p1", name="Bảo tàng", category="culture", ticket_price=120000.0)
    rows = [SimpleNamespace(place_id="p1", estimated_cost=480000.0)]

    # L33 + L35: Even with 1,200,000 actual Expense logged, known_estimated_total stays 4,880,000 (never double-counted).
    summary = compute_trip_budget_summary(
        total_budget=5000000,
        party_size=4,
        itinerary_rows=rows,
        places_by_id={"p1": place},
        logistics={"transportation": legs, "accommodations": stays},
        actual_expenses_total=Decimal("1200000.00"),
    )
    assert summary["known_transport_total"] == 2400000.0
    assert summary["known_accommodation_total"] == 2000000.0
    assert summary["known_ticket_total"] == 480000.0
    assert summary["known_estimated_total"] == 4880000.0
    assert summary["remaining_budget"] == 120000.0
    assert summary["actual_expenses_total"] == 1200000.0
    assert summary["has_unknown_costs"] is False
    assert summary["estimate_scope"] == "known_trip_costs_complete"

    # L34: Unknown accommodation price marks estimate incomplete with explicit warning.
    stays_unknown = normalize_accommodations(
        [{"accommodation_id": "stay-u", "name": "Homestay Chưa Biết Giá", "room_count": 2, "nights": 2, "price_per_room_per_night": None}],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=4,
    )
    partial = compute_trip_budget_summary(
        total_budget=5000000,
        party_size=4,
        itinerary_rows=rows,
        places_by_id={"p1": place},
        logistics={"transportation": legs, "accommodations": stays_unknown},
    )
    assert partial["has_unknown_costs"] is True
    assert partial["unknown_cost_items_count"] == 1
    assert partial["estimate_scope"] == "known_trip_costs_partial"
    assert any("chưa đầy đủ" in w for w in partial["budget_warnings"])


def test_l39_transport_crossing_month_and_year():
    """L39: Overnight transport crossing month-end and year-end normalizes cleanly in Asia/Ho_Chi_Minh."""
    legs = normalize_transport_legs(
        [
            {
                "transport_id": "nye-out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "departure_at": "2026-12-31T22:00:00+07:00",
                "arrival_at": "2027-01-01T06:00:00+07:00",
            },
            {
                "transport_id": "nye-ret",
                "direction": "RETURN",
                "transport_mode": "TRAIN",
                "departure_at": "2027-01-02T20:00:00+07:00",
                "arrival_at": "2027-01-03T05:00:00+07:00",
            },
        ],
        start_date=date(2026, 12, 31),
        end_date=date(2027, 1, 3),
        default_party_size=2,
    )
    events = build_logistics_fixed_events(legs, [], start_date=date(2026, 12, 31), end_date=date(2027, 1, 3))
    schedule = resolve_trip_schedule(start_date=date(2026, 12, 31), end_date=date(2027, 1, 3), fixed_events=events)
    assert schedule.transport_only_days == (1, 4)
    assert schedule.day_activity_windows(2) == [{"start_time": "06:00", "end_time": "24:00"}]
    assert schedule.day_activity_windows(3) == [{"start_time": "00:00", "end_time": "20:00"}]


def test_l40_ai_suggested_service_never_auto_confirmed_or_verified():
    """L40: AI-suggested transport or accommodation cannot be auto-CONFIRMED and cannot claim VERIFIED."""
    with pytest.raises(ValueError, match="CONFIRMED"):
        normalize_transport_legs(
            [
                {
                    "transport_id": "ai-t",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "selection_state": "SUGGESTED",
                    "data_source": "AI_SUGGESTED",
                    "booking_status": "CONFIRMED",
                }
            ],
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            default_party_size=2,
        )
    with pytest.raises(ValueError, match="CONFIRMED"):
        normalize_accommodations(
            [
                {
                    "accommodation_id": "ai-s",
                    "name": "Homestay AI",
                    "selection_state": "SUGGESTED",
                    "data_source": "AI_SUGGESTED",
                    "booking_status": "CONFIRMED",
                }
            ],
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            default_party_size=2,
        )
    unverified_ai = normalize_accommodations(
        [
            {
                "accommodation_id": "ai-s2",
                "name": "Homestay AI",
                "selection_state": "SUGGESTED",
                "data_source": "AI_SUGGESTED",
                "booking_status": "NOT_BOOKED",
                "verification_status": "VERIFIED",
            }
        ],
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        default_party_size=2,
    )
    assert unverified_ai[0]["verification_status"] == "UNVERIFIED"
