from __future__ import annotations

import asyncio

import httpx

from app.main import create_app


def _start(session_id: str, gap_timeout_ms: int = 150) -> dict:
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
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _sim_swap(session_id: str, seq: int, minute: int) -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": f"2026-12-10T22:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{minute:02d}:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 5000,
            "home_geo": "Dhaka",
        },
    }


def test_gap_timeout_and_stale_seq_and_idempotency() -> None:
    async def _run() -> None:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/decide", json=_start("S-GAP", gap_timeout_ms=150))).status_code == 200

            # seq 2 is dropped; send seq 3 -> waits ~150ms, then succeeds
            ev3 = _sim_swap("S-GAP", 3, 5)
            r3 = await client.post("/decide", json=ev3)
            assert r3.status_code == 200
            assert r3.json()["decision"] == "ACK"

            # Late copy of dropped seq 2 -> 409 STALE_SEQ
            r2_late = await client.post("/decide", json=_sim_swap("S-GAP", 2, 3))
            assert r2_late.status_code == 409
            assert r2_late.json() == {"error": "STALE_SEQ"}

            # Duplicate of seq 3 -> 200 ACK
            r3_dup = await client.post("/decide", json=ev3)
            assert r3_dup.status_code == 200
            assert r3_dup.json() == r3.json()

            # Payload mismatch on seq 3 -> 409 PAYLOAD_MISMATCH
            ev3_diff = _sim_swap("S-GAP", 3, 6)
            r3_bad = await client.post("/decide", json=ev3_diff)
            assert r3_bad.status_code == 409
            assert r3_bad.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(_run())


def test_concurrent_sessions_isolated() -> None:
    async def _run() -> None:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # S-SLOW has 800ms gap timeout; S-FAST should not wait on S-SLOW
            await client.post("/decide", json=_start("S-SLOW", gap_timeout_ms=800))
            await client.post("/decide", json=_start("S-FAST", gap_timeout_ms=800))

            slow_task = asyncio.create_task(client.post("/decide", json=_sim_swap("S-SLOW", 3, 5)))
            fast_resp = await client.post("/decide", json=_sim_swap("S-FAST", 2, 2))
            assert fast_resp.status_code == 200
            assert not slow_task.done()
            slow_resp = await slow_task
            assert slow_resp.status_code == 200

    asyncio.run(_run())
