from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def _cust() -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": 10000,
        "home_geo": "Dhaka",
    }


def test_hold_capacity_freeze_verdicts_and_internal_transfer() -> None:
    client = TestClient(create_app())

    start = {
        "session_id": "S-BANK",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 1,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-HOLD-1",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 3000 Taka or more, then hold it for the analysts as an account takeover, and keep checking the rest.",
                    },
                    {
                        "id": "R-FREEZE-1",
                        "priority": 5,
                        "enabled": True,
                        "text": "If the amount is 8000 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.",
                    },
                ],
            },
        },
    }
    assert client.post("/decide", json=start).status_code == 200

    # seq 2: INTERNAL transfer 4000 -> HOLD (uses 1/1 capacity for hour 22)
    t2 = {
        "session_id": "S-BANK",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:10:00+06:00",
        "received_at": "2026-12-10T22:10:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 4000,
        "rail": "INTERNAL",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "A-2", "bank": "Byte City Bank", "name": "C2", "first_seen": None},
    }
    r2 = client.post("/decide", json=t2)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "HOLD"
    assert r2.json()["balance_after"] == 6000

    # seq 3: BILL_PAY 3500 -> rule says HOLD, but capacity exceeded -> APPROVE with HOLD_CAPACITY_EXCEEDED
    b3 = {
        "session_id": "S-BANK",
        "seq": 3,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:15:00+06:00",
        "received_at": "2026-12-10T22:15:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 3500,
        "biller_category": "ELECTRICITY",
    }
    r3 = client.post("/decide", json=b3)
    assert r3.status_code == 200
    assert r3.json()["decision"] == "APPROVE"
    assert r3.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r3.json()["matched_rules"] == ["R-HOLD-1"]
    assert r3.json()["balance_after"] == 2500

    # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> A-2 gets credited 4000!
    v4 = {
        "session_id": "S-BANK",
        "seq": 4,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T22:20:00+06:00",
        "received_at": "2026-12-10T22:20:00+06:00",
        "ref_seq": 2,
        "verdict": "LEGIT",
    }
    assert client.post("/decide", json=v4).status_code == 200

    # seq 5: SALARY_CREDIT 10000 to A-1 -> balance becomes 12500
    s5 = {
        "session_id": "S-BANK",
        "seq": 5,
        "type": "SALARY_CREDIT",
        "ts": "2026-12-10T22:25:00+06:00",
        "received_at": "2026-12-10T22:25:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 10000,
        "source": "ACME Corp",
    }
    r5 = client.post("/decide", json=s5)
    assert r5.status_code == 200
    assert r5.json()["decision"] == "APPROVE"
    assert r5.json()["balance_after"] == 12500

    # seq 6: BILL_PAY 9000 from A-1 -> DECLINE + FREEZE
    b6 = {
        "session_id": "S-BANK",
        "seq": 6,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 9000,
        "biller_category": "GAS",
    }
    r6 = client.post("/decide", json=b6)
    assert r6.status_code == 200
    assert r6.json()["decision"] == "DECLINE"
    assert r6.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert r6.json()["balance_after"] == 12500

    # seq 7: BILL_PAY 100 from frozen A-1 -> DECLINE ACCOUNT_FROZEN
    b7 = {
        "session_id": "S-BANK",
        "seq": 7,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:35:00+06:00",
        "received_at": "2026-12-10T22:35:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 100,
        "biller_category": "GAS",
    }
    r7 = client.post("/decide", json=b7)
    assert r7.status_code == 200
    assert r7.json()["decision"] == "DECLINE"
    assert r7.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert "facts" not in r7.json()

    # seq 8: Frozen account still receives money in (REMITTANCE_IN)
    rem8 = {
        "session_id": "S-BANK",
        "seq": 8,
        "type": "REMITTANCE_IN",
        "ts": "2026-12-10T22:40:00+06:00",
        "received_at": "2026-12-10T22:40:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 2500,
        "source_country": "UAE",
    }
    r8 = client.post("/decide", json=rem8)
    assert r8.status_code == 200
    assert r8.json()["decision"] == "APPROVE"
    assert r8.json()["balance_after"] == 15000


def test_compilation_failed_422_semantics_and_confirmed_fraud() -> None:
    client = TestClient(create_app())

    # 1. Failed SESSION_START (422) -> night still exists with config/accounts, uses default
    bad_start = {
        "session_id": "S-422",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-BAD",
                "default": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
                "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": "unparseable gibberish"}],
            },
        },
    }
    r1 = client.post("/decide", json=bad_start)
    assert r1.status_code == 422
    assert r1.json() == {"error": "COMPILATION_FAILED"}
    # Duplicate of failed SESSION_START gets same 422
    assert client.post("/decide", json=bad_start).status_code == 422

    # seq 2 uses default (HOLD ACCOUNT_TAKEOVER)
    t2 = {
        "session_id": "S-422",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-FRAUD", "bank": "EB", "name": "Bad", "first_seen": None},
    }
    r2 = client.post("/decide", json=t2)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "HOLD"
    assert r2.json()["balance_after"] == 9000

    # seq 3: valid RULES_UPDATE checking counterparty.confirmed_fraud
    ru3 = {
        "session_id": "S-422",
        "seq": 3,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T22:06:00+06:00",
        "received_at": "2026-12-10T22:06:00+06:00",
        "rules": {
            "version": "R-GOOD",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-CF",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the payee is confirmed as fraud equals true, then decline it as mule activity, and don't check any further rules.",
                }
            ],
        },
    }
    assert client.post("/decide", json=ru3).status_code == 200

    # seq 4: failed RULES_UPDATE (422) -> previous valid ruleset (R-GOOD) stays active
    ru4_bad = {
        "session_id": "S-422",
        "seq": 4,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T22:07:00+06:00",
        "received_at": "2026-12-10T22:07:00+06:00",
        "rules": {
            "version": "R-BAD2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-X", "priority": 1, "enabled": True, "text": "invalid text"}],
        },
    }
    r4 = client.post("/decide", json=ru4_bad)
    assert r4.status_code == 422
    assert client.post("/decide", json=ru4_bad).status_code == 422

    # seq 5: ANALYST_VERDICT FRAUD on seq 2 -> releases 1000 back to A-1 AND marks X-FRAUD
    v5 = {
        "session_id": "S-422",
        "seq": 5,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T22:08:00+06:00",
        "received_at": "2026-12-10T22:08:00+06:00",
        "ref_seq": 2,
        "verdict": "FRAUD",
    }
    assert client.post("/decide", json=v5).status_code == 200

    # seq 6: Transfer to X-FRAUD -> R-GOOD is still active, declines with MULE_ACTIVITY, balance_after=10000
    t6 = dict(t2, seq=6, ts="2026-12-10T22:09:00+06:00", amount=500)
    r6 = client.post("/decide", json=t6)
    assert r6.status_code == 200
    assert r6.json()["decision"] == "DECLINE"
    assert r6.json()["reason_codes"] == ["MULE_ACTIVITY"]
    assert r6.json()["balance_after"] == 10000
    assert r6.json()["facts"] == {"counterparty.confirmed_fraud": True}

