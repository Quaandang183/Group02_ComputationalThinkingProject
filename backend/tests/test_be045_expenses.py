"""BE04.5-04 — Delete Expense HTTP, Authorization & Financial Integrity Regression Tests."""
from __future__ import annotations

from decimal import Decimal

from app.database.models import Expense, ExpenseSplit, Trip


def _register(client, email: str, full_name: str, password: str = "TripWise@2026") -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["user"]["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


def _setup_group_trip(client):
    u_a, h_a = _register(client, "exp_owner@example.com", "Owner A")
    u_b, h_b = _register(client, "exp_mem_b@example.com", "Member B")
    u_c, h_c = _register(client, "exp_mem_c@example.com", "Member C")
    u_out, h_out = _register(client, "exp_outsider@example.com", "Outsider D")

    t1 = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-22", "budget": 5000000, "num_people": 3},
        headers=h_a,
    ).json()["trip_id"]
    inv = client.post(f"/api/v1/trips/{t1}/invite", json={}, headers=h_a).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=h_b).status_code == 200
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=h_c).status_code == 200

    t2 = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-25", "end_date": "2026-12-26", "budget": 2000000},
        headers=h_a,
    ).json()["trip_id"]

    return t1, t2, (u_a, h_a), (u_b, h_b), (u_c, h_c), (u_out, h_out)


def test_be045_delete_expense_owner_payer_auth_cross_trip_and_no_orphan_splits(client, db_session):
    t1, t2, (u_a, h_a), (u_b, h_b), (u_c, h_c), (_, h_out) = _setup_group_trip(client)

    # Member B adds expense E1 (600,000 split A, B, C -> each 200k; B's own self-split has is_settled=True!)
    r_e1 = client.post(
        f"/api/v1/trips/{t1}/expenses",
        json={"title": "Lẩu gà lá é", "amount": 600000, "category": "food", "split_type": "EQUAL", "participant_ids": [u_a, u_b, u_c]},
        headers=h_b,
    )
    assert r_e1.status_code == 201, r_e1.text
    e1_id = r_e1.json()["expense"]["expense_id"]

    # Owner A adds expense E2 (300,000 split A, B, C)
    r_e2 = client.post(
        f"/api/v1/trips/{t1}/expenses",
        json={"title": "Cà phê sáng", "amount": 300000, "category": "activities", "split_type": "EQUAL", "participant_ids": [u_a, u_b, u_c]},
        headers=h_a,
    )
    assert r_e2.status_code == 201
    e2_id = r_e2.json()["expense"]["expense_id"]

    # Expense E_other in Trip 2
    r_other = client.post(
        f"/api/v1/trips/{t2}/expenses",
        json={"title": "Trip 2 Expense", "amount": 100000, "split_type": "EQUAL", "participant_ids": [u_a]},
        headers=h_a,
    )
    assert r_other.status_code == 201
    e_other_id = r_other.json()["expense"]["expense_id"]

    # 1. Missing auth -> 401
    assert client.delete(f"/api/v1/trips/{t1}/expenses/{e1_id}").status_code == 401

    # 2. Outsider -> 404
    assert client.delete(f"/api/v1/trips/{t1}/expenses/{e1_id}", headers=h_out).status_code == 404

    # 3. Unauthorized member C (neither owner nor payer of E1) -> 403
    assert client.delete(f"/api/v1/trips/{t1}/expenses/{e1_id}", headers=h_c).status_code == 403

    # 4. Cross-trip expense_id -> 404 and Trip 2 expense untouched!
    assert client.delete(f"/api/v1/trips/{t1}/expenses/{e_other_id}", headers=h_a).status_code == 404
    assert db_session.get(Expense, e_other_id) is not None

    # 5. Nonexistent expense_id -> 404
    assert client.delete(f"/api/v1/trips/{t1}/expenses/999999", headers=h_a).status_code == 404

    # 6. Payer B deletes E1 (verifies payer's own self-split is_settled=True does NOT block deletion!)
    del_b = client.delete(f"/api/v1/trips/{t1}/expenses/{e1_id}", headers=h_b)
    assert del_b.status_code == 200, del_b.text
    b_body = del_b.json()
    assert b_body["deleted"] is True
    assert b_body["deleted_expense_id"] == e1_id
    assert b_body["total_expenses"] == 300000.0
    assert b_body["total_budget"] == 5000000.0
    assert b_body["remaining_budget"] == 4700000.0
    assert b_body["by_category"] == {"activities": 300000.0}
    bal_map = {b["user_id"]: b["net_amount"] for b in b_body["balances"]}
    assert bal_map == {u_a: 200000.0, u_b: -100000.0, u_c: -100000.0}
    assert sum(Decimal(str(v)) for v in bal_map.values()) == Decimal(0)

    # Zero orphan splits for E1 in DB
    db_session.expire_all()
    assert db_session.get(Expense, e1_id) is None
    assert db_session.query(ExpenseSplit).filter(ExpenseSplit.expense_id == e1_id).count() == 0

    # 7. Owner A deletes E2 -> totals & balances return to 0, total_budget unchanged
    del_a = client.delete(f"/api/v1/trips/{t1}/expenses/{e2_id}", headers=h_a)
    assert del_a.status_code == 200, del_a.text
    a_body = del_a.json()
    assert a_body["total_expenses"] == 0.0
    assert a_body["total_budget"] == 5000000.0
    assert a_body["remaining_budget"] == 5000000.0
    assert a_body["transfers"] == []
    assert all(b["net_amount"] == 0.0 for b in a_body["balances"])


def test_be045_delete_expense_blocked_after_settlement_and_on_completed_trip(client, db_session):
    t1, _, (u_a, h_a), (u_b, h_b), _, _ = _setup_group_trip(client)

    # Add E1 (A paid 1,000,000 split A, B)
    r_e1 = client.post(
        f"/api/v1/trips/{t1}/expenses",
        json={"title": "Khách sạn", "amount": 1000000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    assert r_e1.status_code == 201
    e1_id = r_e1.json()["expense"]["expense_id"]
    stl_id = r_e1.json()["transfers"][0]["settlement_id"]

    # Confirm settlement B -> A (500,000)
    r_stl = client.patch(
        f"/api/v1/trips/{t1}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_a},
        headers=h_a,
    )
    assert r_stl.status_code == 200

    # Attempting to delete settled E1 -> 409 EXPENSE_ALREADY_SETTLED
    r_del_settled = client.delete(f"/api/v1/trips/{t1}/expenses/{e1_id}", headers=h_a)
    assert r_del_settled.status_code == 409
    assert r_del_settled.json()["error"]["code"] == "EXPENSE_ALREADY_SETTLED"
    assert db_session.get(Expense, e1_id) is not None

    # Add E2 AFTER settlement -> deleting E2 is still allowed!
    r_e2 = client.post(
        f"/api/v1/trips/{t1}/expenses",
        json={"title": "Nhập nhầm", "amount": 200000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_b,
    )
    assert r_e2.status_code == 201
    e2_id = r_e2.json()["expense"]["expense_id"]
    r_del_e2 = client.delete(f"/api/v1/trips/{t1}/expenses/{e2_id}", headers=h_b)
    assert r_del_e2.status_code == 200
    assert r_del_e2.json()["total_expenses"] == 1000000.0
    assert all(b["net_amount"] == 0.0 for b in r_del_e2.json()["balances"])

    # Completed trip blocks deleting any expense -> 409
    r_e3 = client.post(
        f"/api/v1/trips/{t1}/expenses",
        json={"title": "Trà sữa", "amount": 100000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    e3_id = r_e3.json()["expense"]["expense_id"]
    trip = db_session.get(Trip, t1)
    trip.status = "COMPLETED"
    db_session.commit()
    assert client.delete(f"/api/v1/trips/{t1}/expenses/{e3_id}", headers=h_a).status_code == 409
