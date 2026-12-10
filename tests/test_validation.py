from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def _session_start(session_id: str = "S-VAL") -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 200,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _transfer(session_id: str = "S-VAL", seq: int = 2, **overrides) -> dict:
    ev = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:01+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 5000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }
    ev.update(overrides)
    return ev


def test_health() -> None:
    client = TestClient(create_app())
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_malformed_json_and_non_object() -> None:
    client = TestClient(create_app())
    r1 = client.post("/decide", content=b"{bad json", headers={"content-type": "application/json"})
    assert r1.status_code == 400
    assert r1.json() == {"error": "MALFORMED_JSON"}

    r2 = client.post("/decide", json=[1, 2, 3])
    assert r2.status_code == 400
    assert r2.json() == {"error": "MALFORMED_JSON"}


def test_missing_and_invalid_fields() -> None:
    client = TestClient(create_app())
    assert client.post("/decide", json=_session_start()).status_code == 200

    # Unknown session
    r = client.post("/decide", json=_transfer(session_id="NOPE"))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_SESSION"}

    # Unknown type
    r = client.post("/decide", json=_transfer(type="WIRE_MAGIC"))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_TYPE"}

    # Missing required field
    bad = _transfer()
    del bad["rail"]
    r = client.post("/decide", json=bad)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}

    # Null required field
    bad2 = _transfer(amount=None)
    r = client.post("/decide", json=bad2)
    assert r.status_code == 400
    assert r.json() == {"error": "MISSING_FIELD"}

    # Non-positive amount
    r = client.post("/decide", json=_transfer(amount=0))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}

    # Boolean as int (True is int subclass in Python!)
    r = client.post("/decide", json=_transfer(amount=True))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}

    # Unknown rail
    r = client.post("/decide", json=_transfer(rail="SWIFT"))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}

    # Malformed timestamp
    r = client.post("/decide", json=_transfer(ts="not-a-timestamp"))
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_FIELD"}

    # Unknown account
    r = client.post("/decide", json=_transfer(account_id="A-999"))
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

    # Unknown internal counterparty account
    bad_cp = _transfer(rail="INTERNAL")
    bad_cp["counterparty"]["account_id"] = "A-999"
    r = client.post("/decide", json=bad_cp)
    assert r.status_code == 400
    assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

    # 400 did NOT consume seq 2! Valid seq 2 should still succeed now
    valid = _transfer(seq=2, extra_ignored_field="hello")
    r = client.post("/decide", json=valid)
    assert r.status_code == 200
    assert r.json()["decision"] == "APPROVE"
    assert r.json()["balance_after"] == 9000
