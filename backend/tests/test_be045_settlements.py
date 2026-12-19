"""BE04.5-05 — Debt Settlement Scenarios A-G, Invariants, Concurrency & Migration Review."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from app.database.models import Expense, ExpenseSplit, TripSettlement

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "migrations"


def _register(client, email: str, full_name: str, password: str = "TripWise@2026") -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["user"]["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


def _assert_financial_invariants(summary: dict, *, expected_budget: float, expected_total_expenses: float):
    assert summary["total_budget"] == expected_budget
    assert summary["total_expenses"] == expected_total_expenses
    assert summary["remaining_budget"] == expected_budget - expected_total_expenses
    net_sum = sum((Decimal(str(b["net_amount"])) for b in summary["balances"]), Decimal(0))
    assert net_sum == Decimal(0), f"Group net balance invariant violated: {summary['balances']}"
    for exp in summary["expenses"]:
        split_sum = sum((Decimal(str(s["owed_amount"])) for s in exp["splits"]), Decimal(0))
        assert split_sum == Decimal(str(exp["amount"])), f"Split sum mismatch on expense {exp['expense_id']}"


def _create_trip_with_members(client, member_specs: list[tuple[str, str]], *, budget: int = 5000000):
    users = [_register(client, email, name) for email, name in member_specs]
    owner_id, h_owner = users[0]
    t_res = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-22", "budget": budget, "num_people": len(users)},
        headers=h_owner,
    )
    assert t_res.status_code == 201, t_res.text
    trip_id = t_res.json()["trip_id"]
    if len(users) > 1:
        inv = client.post(f"/api/v1/trips/{trip_id}/invite", json={}, headers=h_owner).json()["invite_code"]
        for _, headers in users[1:]:
            assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=headers).status_code == 200
    return trip_id, users


def test_be045_settlement_scenario_a_two_members_and_auth_guards(client, db_session):
    """Scenario A: A pays 1,000,000 split A & B -> B owes A 500,000 -> A confirms -> balances 0, total 1,000,000."""
    trip_id, [(u_a, h_a), (u_b, h_b)] = _create_trip_with_members(
        client, [("sa_a@example.com", "A"), ("sa_b@example.com", "B")]
    )
    _, h_out = _register(client, "sa_out@example.com", "Outsider")

    r_exp = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Homestay", "amount": 1000000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    assert r_exp.status_code == 201
    summary0 = r_exp.json()
    _assert_financial_invariants(summary0, expected_budget=5000000.0, expected_total_expenses=1000000.0)
    assert len(summary0["transfers"]) == 1
    tr = summary0["transfers"][0]
    assert tr["from_user_id"] == u_b and tr["to_user_id"] == u_a and tr["amount"] == 500000.0
    stl_id = tr["settlement_id"]

    # Outsider denied (404)
    assert client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_a},
        headers=h_out,
    ).status_code == 404

    # Debtor B CANNOT self-settle own debt -> 403
    assert client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_a},
        headers=h_b,
    ).status_code == 403

    # Invalid amounts (0, negative, partial, exceeding) & wrong participants & is_settled=false -> 422
    for bad_body in (
        {"is_settled": False, "amount": 500000},
        {"is_settled": True, "amount": 0},
        {"is_settled": True, "amount": -100},
        {"is_settled": True, "amount": 250000},
        {"is_settled": True, "amount": 600000},
        {"is_settled": True, "amount": 500000, "from_user_id": u_a, "to_user_id": u_b},
        {"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_b},
    ):
        r_bad = client.patch(f"/api/v1/trips/{trip_id}/settlements/{stl_id}", json=bad_body, headers=h_a)
        assert r_bad.status_code == 422, f"Expected 422 for {bad_body}, got {r_bad.status_code}: {r_bad.text}"

    # Creditor A confirms receipt -> 200
    r_ok = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_a},
        headers=h_a,
    )
    assert r_ok.status_code == 200, r_ok.text
    after = r_ok.json()
    _assert_financial_invariants(after, expected_budget=5000000.0, expected_total_expenses=1000000.0)
    assert after["transfers"] == []
    assert all(b["net_amount"] == 0.0 for b in after["balances"])
    assert len(after["settlements"]) == 1
    assert after["settlements"][0]["settlement_id"] == stl_id
    assert after["settlements"][0]["confirmed_by_user_id"] == u_a

    # Reload from DB & GET /expenses -> zero expenses created, durable settlement persisted
    db_session.expire_all()
    assert db_session.query(Expense).filter(Expense.trip_id == trip_id).count() == 1
    rows = db_session.query(TripSettlement).filter(TripSettlement.trip_id == trip_id).all()
    assert len(rows) == 1 and Decimal(str(rows[0].amount)) == Decimal("500000.00")

    reloaded = client.get(f"/api/v1/trips/{trip_id}/expenses", headers=h_b).json()
    assert reloaded["transfers"] == []
    assert len(reloaded["settlements"]) == 1
    assert reloaded["total_expenses"] == 1000000.0


def test_be045_settlement_scenario_b_three_members_partial_group_order(client):
    """Scenario B: A pays 900,000 split A, B, C -> B settles 300k first -> C still owes exact 300k."""
    trip_id, [(u_a, h_a), (u_b, h_b), (u_c, h_c)] = _create_trip_with_members(
        client, [("sb_a@example.com", "A"), ("sb_b@example.com", "B"), ("sb_c@example.com", "C")]
    )
    r_exp = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Xe 7 chỗ", "amount": 900000, "split_type": "EQUAL", "participant_ids": [u_a, u_b, u_c]},
        headers=h_a,
    )
    assert r_exp.status_code == 201
    transfers = r_exp.json()["transfers"]
    tr_b = next(t for t in transfers if t["from_user_id"] == u_b)
    tr_c = next(t for t in transfers if t["from_user_id"] == u_c)
    assert tr_b["amount"] == 300000.0 and tr_c["amount"] == 300000.0

    # B settles first (A confirms)
    r_b = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{tr_b['settlement_id']}",
        json={"is_settled": True, "amount": 300000},
        headers=h_a,
    )
    assert r_b.status_code == 200
    mid = r_b.json()
    _assert_financial_invariants(mid, expected_budget=5000000.0, expected_total_expenses=900000.0)
    bal_mid = {b["user_id"]: b["net_amount"] for b in mid["balances"]}
    assert bal_mid == {u_a: 300000.0, u_b: 0.0, u_c: -300000.0}
    assert len(mid["transfers"]) == 1
    assert mid["transfers"][0]["from_user_id"] == u_c and mid["transfers"][0]["amount"] == 300000.0

    # C's settlement_id remains valid and can be confirmed cleanly
    r_c = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{tr_c['settlement_id']}",
        json={"is_settled": True, "amount": 300000},
        headers=h_a,
    )
    assert r_c.status_code == 200
    assert r_c.json()["transfers"] == []
    assert len(r_c.json()["settlements"]) == 2


def test_be045_settlement_scenario_c_netting_does_not_mutate_expense_splits(client, db_session):
    """Scenario C: Multi-payer netting (A pays 600k, B pays 300k for A,B,C -> C owes A 300k)."""
    trip_id, [(u_a, h_a), (u_b, h_b), (u_c, h_c)] = _create_trip_with_members(
        client, [("sc_a@example.com", "A"), ("sc_b@example.com", "B"), ("sc_c@example.com", "C")]
    )
    assert client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Bữa trưa", "amount": 600000, "split_type": "EQUAL", "participant_ids": [u_a, u_b, u_c]},
        headers=h_a,
    ).status_code == 201
    r2 = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Cà phê", "amount": 300000, "split_type": "EQUAL", "participant_ids": [u_a, u_b, u_c]},
        headers=h_b,
    )
    assert r2.status_code == 201
    transfers = r2.json()["transfers"]
    assert len(transfers) == 1
    tr = transfers[0]
    assert tr["from_user_id"] == u_c and tr["to_user_id"] == u_a and tr["amount"] == 300000.0

    # Member B (not creditor A) cannot confirm -> 403
    assert client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{tr['settlement_id']}",
        json={"is_settled": True, "amount": 300000},
        headers=h_b,
    ).status_code == 403

    # Creditor A confirms -> balances all 0, ExpenseSplits NOT bulk-mutated!
    r_ok = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{tr['settlement_id']}",
        json={"is_settled": True, "amount": 300000},
        headers=h_a,
    )
    assert r_ok.status_code == 200
    _assert_financial_invariants(r_ok.json(), expected_budget=5000000.0, expected_total_expenses=900000.0)
    assert all(b["net_amount"] == 0.0 for b in r_ok.json()["balances"])

    # Verify non-payer ExpenseSplits remain untouched (is_settled=False) because netting lives in trip_settlements!
    db_session.expire_all()
    non_payer_splits = [
        s
        for e in db_session.query(Expense).filter(Expense.trip_id == trip_id).all()
        for s in e.splits
        if s.user_id != e.payer_id
    ]
    assert len(non_payer_splits) == 4
    assert all(s.is_settled is False for s in non_payer_splits)


def test_be045_settlement_scenarios_d_e_f_new_debt_idempotent_retry_stale_and_cross_trip(client, db_session):
    """Scenarios D, E, F: New debt after settlement, idempotent retry, stale ID 409, cross-trip 404."""
    trip1, [(u_a, h_a), (u_b, h_b)] = _create_trip_with_members(
        client, [("sdef_a@example.com", "A"), ("sdef_b@example.com", "B")]
    )
    trip2 = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-25", "end_date": "2026-12-26", "budget": 3000000},
        headers=h_a,
    ).json()["trip_id"]

    # First expense: A pays 1,000,000 -> B owes A 500,000
    r1 = client.post(
        f"/api/v1/trips/{trip1}/expenses",
        json={"title": "Đợt 1", "amount": 1000000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    stl1 = r1.json()["transfers"][0]["settlement_id"]

    # Cross-trip settlement ID rejected with 404
    assert client.patch(
        f"/api/v1/trips/{trip2}/settlements/{stl1}",
        json={"is_settled": True, "amount": 500000},
        headers=h_a,
    ).status_code == 404

    # Confirm stl1
    c1 = client.patch(
        f"/api/v1/trips/{trip1}/settlements/{stl1}",
        json={"is_settled": True, "amount": 500000},
        headers=h_a,
    )
    assert c1.status_code == 200 and c1.json()["already_settled"] is False

    # Scenario E: Retry same request multiple times -> 200 idempotent, still ONLY 1 DB row!
    c1_retry = client.patch(
        f"/api/v1/trips/{trip1}/settlements/{stl1}",
        json={"is_settled": True, "amount": 500000},
        headers=h_a,
    )
    assert c1_retry.status_code == 200 and c1_retry.json()["already_settled"] is True
    assert db_session.query(TripSettlement).filter(TripSettlement.trip_id == trip1).count() == 1

    # Scenario D: New expense between SAME A & B -> creates NEW unpaid transfer with DIFFERENT settlement_id!
    r2 = client.post(
        f"/api/v1/trips/{trip1}/expenses",
        json={"title": "Đợt 2", "amount": 400000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    assert r2.status_code == 201
    assert len(r2.json()["transfers"]) == 1
    tr2 = r2.json()["transfers"][0]
    stl2 = tr2["settlement_id"]
    assert stl2 != stl1
    assert tr2["amount"] == 200000.0 and tr2["is_settled"] is False

    # Re-sending old stl1 MUST NOT settle new debt stl2!
    old_replay = client.patch(
        f"/api/v1/trips/{trip1}/settlements/{stl1}",
        json={"is_settled": True, "amount": 500000},
        headers=h_a,
    )
    assert old_replay.status_code == 200
    assert len(old_replay.json()["transfers"]) == 1
    assert old_replay.json()["transfers"][0]["settlement_id"] == stl2

    # Scenario F: Stale settlement ID after ledger changes -> 409 STALE_SETTLEMENT!
    r3 = client.post(
        f"/api/v1/trips/{trip1}/expenses",
        json={"title": "Đợt 3", "amount": 200000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    assert r3.status_code == 201
    r_stale = client.patch(
        f"/api/v1/trips/{trip1}/settlements/{stl2}",
        json={"is_settled": True, "amount": 200000},
        headers=h_a,
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "STALE_SETTLEMENT"

    # Reloaded transfer (300,000) succeeds cleanly
    stl3 = r3.json()["transfers"][0]["settlement_id"]
    assert r3.json()["transfers"][0]["amount"] == 300000.0
    r_final = client.patch(
        f"/api/v1/trips/{trip1}/settlements/{stl3}",
        json={"is_settled": True, "amount": 300000},
        headers=h_a,
    )
    assert r_final.status_code == 200
    _assert_financial_invariants(r_final.json(), expected_budget=5000000.0, expected_total_expenses=1600000.0)
    assert r_final.json()["transfers"] == []
    assert len(r_final.json()["settlements"]) == 2


def test_be045_settlement_scenario_g_odd_vnd_101_split_exact_decimal(client):
    """Scenario G: 101 VND split equally between 2 members -> exact shares summing to 101, zero lost VND."""
    trip_id, [(u_a, h_a), (u_b, h_b)] = _create_trip_with_members(
        client, [("sg_a@example.com", "A"), ("sg_b@example.com", "B")]
    )
    r = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Gửi xe lẻ", "amount": 101, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    )
    assert r.status_code == 201
    body = r.json()
    _assert_financial_invariants(body, expected_budget=5000000.0, expected_total_expenses=101.0)
    shares = sorted(Decimal(str(s["owed_amount"])) for s in body["expense"]["splits"])
    assert shares == [Decimal("50.0"), Decimal("51.0")] or shares == [Decimal("50"), Decimal("51")]
    assert sum(shares, Decimal(0)) == Decimal("101")

    tr = body["transfers"][0]
    owed = Decimal(str(tr["amount"]))
    assert owed in (Decimal("50"), Decimal("51"))
    r_stl = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{tr['settlement_id']}",
        json={"is_settled": True, "amount": str(owed)},
        headers=h_a,
    )
    assert r_stl.status_code == 200
    _assert_financial_invariants(r_stl.json(), expected_budget=5000000.0, expected_total_expenses=101.0)
    assert all(b["net_amount"] == 0.0 for b in r_stl.json()["balances"])


def test_be045_migration_sql_static_review():
    """Static verification of BE04.5 PostgreSQL/Supabase migration and non-destructive rollback."""
    up_sql = (MIGRATIONS_DIR / "20261218_04_be045_profile_and_settlements.sql").read_text(encoding="utf-8")
    down_sql = (MIGRATIONS_DIR / "20261218_04_be045_profile_and_settlements.rollback.sql").read_text(encoding="utf-8")
    readme = (MIGRATIONS_DIR / "README.md").read_text(encoding="utf-8")

    active_up = "\n".join(
        ln.strip() for ln in up_sql.splitlines() if ln.strip() and not ln.strip().startswith("--")
    )
    assert "DROP TABLE" not in active_up.upper()
    assert "TRUNCATE" not in active_up.upper()
    assert "DELETE FROM" not in active_up.upper()
    assert "ADD COLUMN IF NOT EXISTS bio TEXT" in up_sql
    assert "ADD COLUMN IF NOT EXISTS language VARCHAR(20)" in up_sql
    assert "ADD COLUMN IF NOT EXISTS currency VARCHAR(10)" in up_sql
    assert "CREATE TABLE IF NOT EXISTS trip_settlements" in up_sql
    assert "CHECK (amount > 0)" in up_sql
    assert "CHECK (from_user_id <> to_user_id)" in up_sql
    assert "UNIQUE (trip_id, settlement_key)" in up_sql
    assert "ON DELETE RESTRICT" in up_sql
    assert "ENABLE ROW LEVEL SECURITY" in up_sql

    active_down = [ln.strip() for ln in down_sql.splitlines() if ln.strip() and not ln.strip().startswith("--")]
    assert all("DROP TABLE" not in ln.upper() and "DROP COLUMN" not in ln.upper() for ln in active_down)
    assert "20261218_04_be045_profile_and_settlements.sql" in readme
