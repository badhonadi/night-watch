"""Independent edge-case & QA test suite for Night Watch.

Note on specification review:
`docs/source/` is not present in this repository, so expected behaviors below
are derived from `README.md` and the public HTTP contract (`GET /health`,
`POST /decide`). Cases where the specification is ambiguous without the
original PDFs are explicitly marked in their docstrings.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.main import create_app


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 2,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _session_start(
    session_id: str,
    *,
    accounts: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 120,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules if rules is not None else [],
            },
        },
    }


def _transfer(
    session_id: str,
    seq: int,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    rail: str = "NPSB",
    cp_account_id: str = "EXT-999",
    minute: int = 5,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": f"2026-12-10T22:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{minute:02d}:00+06:00",
        "customer": _customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Byte City Bank" if rail == "INTERNAL" else "Other Bank",
            "name": "Recipient",
            "first_seen": None,
        },
    }


def _salary_credit(
    session_id: str,
    seq: int,
    *,
    account_id: str = "A-1",
    amount: int = 2000,
    minute: int = 10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": f"2026-12-10T22:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{minute:02d}:00+06:00",
        "customer": _customer(),
        "account_id": account_id,
        "amount": amount,
        "source": "Employer Corp",
    }


def _session_end(session_id: str, seq: int, minute: int = 50) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": f"2026-12-10T22:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{minute:02d}:00+06:00",
    }


# ---------------------------------------------------------------------------
# 1. INTERNAL transfer to an unknown receiving account
# ---------------------------------------------------------------------------


def test_internal_transfer_to_unknown_account() -> None:
    """An INTERNAL transfer to a counterparty not in session accounts must be rejected with 400 UNKNOWN_ACCOUNT and leave balances unchanged."""

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=_session_start("S-INT"))).status_code == 200

            bad_internal = _transfer(
                "S-INT", 2, amount=1500, rail="INTERNAL", cp_account_id="A-UNKNOWN"
            )
            r = await client.post("/decide", json=bad_internal)
            assert r.status_code == 400
            assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

            # Verify seq 2 was not consumed and balance is still 10000
            ok_transfer = _transfer("S-INT", 2, amount=1500, rail="INTERNAL", cp_account_id="A-2")
            r_ok = await client.post("/decide", json=ok_transfer)
            assert r_ok.status_code == 200
            assert r_ok.json()["decision"] == "APPROVE"
            assert r_ok.json()["balance_after"] == 8500

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. SESSION_END behavior and repeated SESSION_END
# ---------------------------------------------------------------------------


def test_session_end_and_repeated_session_end() -> None:
    """
    Expected behavior:
    - First SESSION_END returns 200 ACK.
    - Replaying the exact same SESSION_END (same seq and payload) is idempotent (200 ACK).
    - SPECIFICATION CLARIFICATION NEEDED: Without `docs/source/`, it is ambiguous whether
      a new SESSION_END at seq+1 (or transactions after SESSION_END) should be rejected
      as session-closed or simply ACKed. This test verifies idempotent replay and records
      the current behavior for a second SESSION_END at seq+1.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=_session_start("S-END"))).status_code == 200

            end1 = _session_end("S-END", 2)
            r1 = await client.post("/decide", json=end1)
            assert r1.status_code == 200
            assert r1.json()["decision"] == "ACK"

            # Idempotent replay of exact same SESSION_END
            r1_dup = await client.post("/decide", json=end1)
            assert r1_dup.status_code == 200
            assert r1_dup.json() == r1.json()

            # Repeated SESSION_END with a new sequence number (current implementation ACKs)
            end2 = _session_end("S-END", 3, minute=51)
            r2 = await client.post("/decide", json=end2)
            assert r2.status_code == 200
            assert r2.json()["decision"] == "ACK"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Failed RULES_UPDATE followed by a valid RULES_UPDATE
# ---------------------------------------------------------------------------


def test_failed_rules_update_followed_by_valid_rules_update() -> None:
    """
    Expected behavior:
    - A RULES_UPDATE with uncompilable rule text returns 422 COMPILATION_FAILED.
    - The previous ruleset remains active (transactions still follow the prior rules).
    - A subsequent valid RULES_UPDATE at the next seq returns 200 ACK and takes effect.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            initial_rules = [
                {
                    "id": "R-INIT",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 5000 Taka or more, then decline it as mule activity, and don't check any further rules.",
                }
            ]
            assert (
                await client.post("/decide", json=_session_start("S-RULE", rules=initial_rules))
            ).status_code == 200

            bad_update = {
                "session_id": "S-RULE",
                "seq": 2,
                "type": "RULES_UPDATE",
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "rules": {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-BROKEN",
                            "priority": 1,
                            "enabled": True,
                            "text": "This is completely invalid rule syntax without stop flag.",
                        }
                    ],
                },
            }
            r_bad = await client.post("/decide", json=bad_update)
            assert r_bad.status_code == 422
            assert r_bad.json() == {"error": "COMPILATION_FAILED"}

            # Prior rule R-INIT must still be active
            t3 = _transfer("S-RULE", 3, amount=6000)
            r3 = await client.post("/decide", json=t3)
            assert r3.status_code == 200
            assert r3.json()["decision"] == "DECLINE"
            assert r3.json()["matched_rules"] == ["R-INIT"]

            # Valid RULES_UPDATE replaces R-INIT
            good_update = {
                "session_id": "S-RULE",
                "seq": 4,
                "type": "RULES_UPDATE",
                "ts": "2026-12-10T22:06:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "rules": {
                    "version": "R-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD-NEW",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 5000 Taka or more, then hold it for the analysts as an account takeover, and don't check any further rules.",
                        }
                    ],
                },
            }
            r_good = await client.post("/decide", json=good_update)
            assert r_good.status_code == 200
            assert r_good.json()["decision"] == "ACK"

            t5 = _transfer("S-RULE", 5, amount=6000, minute=7)
            r5 = await client.post("/decide", json=t5)
            assert r5.status_code == 200
            assert r5.json()["decision"] == "HOLD"
            assert r5.json()["matched_rules"] == ["R-HOLD-NEW"]

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Duplicate event submitted concurrently
# ---------------------------------------------------------------------------


def test_duplicate_event_submitted_concurrently() -> None:
    """
    Expected behavior:
    - Submitting the exact same event concurrently (both in-order and out-of-order pending)
      must execute the transaction only once, return identical 200 responses to both callers,
      and debit the account balance only once.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=_session_start("S-DUP"))).status_code == 200

            # In-order concurrent duplicate at seq 2
            ev2 = _transfer("S-DUP", 2, amount=2000)
            r2_a, r2_b = await asyncio.gather(
                client.post("/decide", json=ev2),
                client.post("/decide", json=ev2),
            )
            assert r2_a.status_code == 200
            assert r2_b.status_code == 200
            assert r2_a.json() == r2_b.json()
            assert r2_a.json()["balance_after"] == 8000

            # Out-of-order concurrent duplicate at seq 4 while seq 3 is missing, then send seq 3
            ev4 = _transfer("S-DUP", 4, amount=1000, minute=8)
            ev3 = _transfer("S-DUP", 3, amount=500, minute=7)

            async def _send_seq3() -> httpx.Response:
                await asyncio.sleep(0.03)
                return await client.post("/decide", json=ev3)

            r4_a, r4_b, r3 = await asyncio.gather(
                client.post("/decide", json=ev4),
                client.post("/decide", json=ev4),
                _send_seq3(),
            )
            assert r3.status_code == 200
            assert r3.json()["balance_after"] == 7500
            assert r4_a.status_code == 200
            assert r4_b.status_code == 200
            assert r4_a.json() == r4_b.json()
            assert r4_a.json()["balance_after"] == 6500

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Same sequence number with different payloads submitted concurrently
# ---------------------------------------------------------------------------


def test_same_seq_different_payloads_concurrently() -> None:
    """
    Expected behavior:
    - When two requests share the same seq but have different payloads concurrently,
      one succeeds (200) and the conflicting one is rejected with 409 PAYLOAD_MISMATCH.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=_session_start("S-CONF"))).status_code == 200

            ev2_a = _transfer("S-CONF", 2, amount=1000)
            ev2_b = _transfer("S-CONF", 2, amount=2000)

            r_a, r_b = await asyncio.gather(
                client.post("/decide", json=ev2_a),
                client.post("/decide", json=ev2_b),
            )
            statuses = sorted([r_a.status_code, r_b.status_code])
            assert statuses == [200, 409]
            conflict = r_a if r_a.status_code == 409 else r_b
            assert conflict.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. Two simultaneous withdrawals from the same account
# ---------------------------------------------------------------------------


def test_two_simultaneous_withdrawals_same_account() -> None:
    """
    Expected behavior:
    - Account A-1 starts with 5000 Taka.
    - Two simultaneous withdrawals of 4000 Taka each (seq 2 and seq 3) are serialized
      by session ordering: seq 2 is APPROVE (balance 1000) and seq 3 is DECLINE
      with INSUFFICIENT_FUNDS (balance remains 1000, never negative).
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            start = _session_start(
                "S-RACE",
                accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
            )
            assert (await client.post("/decide", json=start)).status_code == 200

            w2 = _transfer("S-RACE", 2, amount=4000, minute=5)
            w3 = _transfer("S-RACE", 3, amount=4000, minute=6)

            r2, r3 = await asyncio.gather(
                client.post("/decide", json=w2),
                client.post("/decide", json=w3),
            )
            assert r2.status_code == 200
            assert r3.status_code == 200
            assert r2.json()["decision"] == "APPROVE"
            assert r2.json()["balance_after"] == 1000
            assert r3.json()["decision"] == "DECLINE"
            assert r3.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert r3.json()["balance_after"] == 1000

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 7. Multiple sessions processing independently
# ---------------------------------------------------------------------------


def test_multiple_sessions_independent_state() -> None:
    """
    Expected behavior:
    - Two sessions using the same account_id (A-1) and same seq numbers must not share
      balances, frozen status, or rulesets.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            freeze_rule = [
                {
                    "id": "R-FRZ",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the amount is 3000 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.",
                }
            ]
            assert (
                await client.post("/decide", json=_session_start("S-ISO-1", rules=freeze_rule))
            ).status_code == 200
            assert (
                await client.post("/decide", json=_session_start("S-ISO-2", rules=[]))
            ).status_code == 200

            # Freeze A-1 in S-ISO-1
            r1 = await client.post("/decide", json=_transfer("S-ISO-1", 2, amount=4000))
            assert r1.status_code == 200
            assert r1.json()["decision"] == "DECLINE"
            assert r1.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

            # A-1 in S-ISO-2 must still be unfrozen and start with 10000 balance
            r2 = await client.post("/decide", json=_transfer("S-ISO-2", 2, amount=4000))
            assert r2.status_code == 200
            assert r2.json()["decision"] == "APPROVE"
            assert r2.json()["balance_after"] == 6000

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 8. Incoming payments to frozen accounts
# ---------------------------------------------------------------------------


def test_incoming_payment_to_frozen_account() -> None:
    """
    Expected behavior:
    - Once A-1 is frozen, outgoing transactions are declined with ACCOUNT_FROZEN.
    - SPECIFICATION CLARIFICATION NEEDED: Without `docs/source/`, it is ambiguous whether
      incoming credits (SALARY_CREDIT / REMITTANCE_IN) to a frozen account should be
      accepted or declined. Currently, SALARY_CREDIT is APPROVE'd and credits the balance
      while subsequent outgoing transactions remain DECLINE'd with ACCOUNT_FROZEN.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            freeze_rule = [
                {
                    "id": "R-FRZ",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the amount is 5000 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.",
                }
            ]
            assert (
                await client.post("/decide", json=_session_start("S-FRZ-IN", rules=freeze_rule))
            ).status_code == 200

            # Trigger freeze on A-1
            r_frz = await client.post("/decide", json=_transfer("S-FRZ-IN", 2, amount=5000))
            assert r_frz.status_code == 200
            assert r_frz.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

            # Incoming SALARY_CREDIT to frozen A-1
            r_in = await client.post("/decide", json=_salary_credit("S-FRZ-IN", 3, amount=2500))
            assert r_in.status_code == 200
            assert r_in.json()["decision"] == "APPROVE"
            assert r_in.json()["balance_after"] == 12500

            # Subsequent outgoing transfer is still declined as ACCOUNT_FROZEN with updated balance
            r_out = await client.post("/decide", json=_transfer("S-FRZ-IN", 4, amount=100))
            assert r_out.status_code == 200
            assert r_out.json()["decision"] == "DECLINE"
            assert r_out.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
            assert r_out.json()["balance_after"] == 12500

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 9. Repeated ANALYST_VERDICT events
# ---------------------------------------------------------------------------


def test_repeated_analyst_verdict_does_not_double_refund() -> None:
    """
    Expected behavior:
    - First ANALYST_VERDICT (FRAUD) on a held transaction refunds the held amount once.
    - A second ANALYST_VERDICT at a new seq referencing the same ref_seq must not
      double-refund the account.
    - SPECIFICATION CLARIFICATION NEEDED: Whether a duplicate verdict at a new seq should
      return 200 ACK (no-op) or an error code is not specified without `docs/source/`.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            hold_rule = [
                {
                    "id": "R-HLD",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the amount is 3000 Taka or more, then hold it for the analysts as an account takeover, and don't check any further rules.",
                }
            ]
            assert (
                await client.post("/decide", json=_session_start("S-VER", rules=hold_rule))
            ).status_code == 200

            # seq 2: 4000 held -> balance 6000
            r2 = await client.post("/decide", json=_transfer("S-VER", 2, amount=4000))
            assert r2.status_code == 200
            assert r2.json()["decision"] == "HOLD"
            assert r2.json()["balance_after"] == 6000

            # seq 3: first FRAUD verdict -> refunds 4000 (balance back to 10000)
            v3 = {
                "session_id": "S-VER",
                "seq": 3,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:10:00+06:00",
                "received_at": "2026-12-10T22:10:00+06:00",
                "ref_seq": 2,
                "verdict": "FRAUD",
            }
            assert (await client.post("/decide", json=v3)).status_code == 200

            # seq 4: repeated FRAUD verdict on same ref_seq -> must NOT refund another 4000
            v4 = {**v3, "seq": 4, "ts": "2026-12-10T22:11:00+06:00", "received_at": "2026-12-10T22:11:00+06:00"}
            r4 = await client.post("/decide", json=v4)
            assert r4.status_code == 200
            assert r4.json()["decision"] == "ACK"

            # seq 5: small approved transfer of 500 -> balance must be 9500 (not 13500)
            r5 = await client.post("/decide", json=_transfer("S-VER", 5, amount=500, minute=12))
            assert r5.status_code == 200
            assert r5.json()["decision"] == "APPROVE"
            assert r5.json()["balance_after"] == 9500

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 10. Insufficient funds and balance consistency
# ---------------------------------------------------------------------------


def test_insufficient_funds_and_balance_consistency() -> None:
    """
    Expected behavior:
    - Declined insufficient-funds transactions must not modify balance.
    - Exact-balance withdrawal succeeds and leaves balance_after == 0.
    - Subsequent withdrawal of 1 Taka is declined with INSUFFICIENT_FUNDS.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            start = _session_start(
                "S-BAL",
                accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
            )
            assert (await client.post("/decide", json=start)).status_code == 200

            # Try 1500 -> DECLINE INSUFFICIENT_FUNDS, balance stays 1000
            r2 = await client.post("/decide", json=_transfer("S-BAL", 2, amount=1500))
            assert r2.status_code == 200
            assert r2.json()["decision"] == "DECLINE"
            assert r2.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert r2.json()["balance_after"] == 1000

            # Exact 1000 -> APPROVE, balance becomes 0
            r3 = await client.post("/decide", json=_transfer("S-BAL", 3, amount=1000, minute=6))
            assert r3.status_code == 200
            assert r3.json()["decision"] == "APPROVE"
            assert r3.json()["balance_after"] == 0

            # 1 Taka when balance is 0 -> DECLINE INSUFFICIENT_FUNDS
            r4 = await client.post("/decide", json=_transfer("S-BAL", 4, amount=1, minute=7))
            assert r4.status_code == 200
            assert r4.json()["decision"] == "DECLINE"
            assert r4.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert r4.json()["balance_after"] == 0

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 11. Missing sequence and late event handling
# ---------------------------------------------------------------------------


def test_missing_sequence_and_late_event_handling() -> None:
    """
    Expected behavior:
    - When seq 2 is missing and seq 3 arrives, seq 3 waits up to gap_timeout_ms and then
      processes normally.
    - When seq 2 arrives after the gap timeout skipped it, it is rejected with 409 STALE_SEQ
      and does not alter the account balance.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (
                await client.post("/decide", json=_session_start("S-LATE", gap_timeout_ms=80))
            ).status_code == 200

            # Send seq 3 without seq 2
            r3 = await client.post("/decide", json=_transfer("S-LATE", 3, amount=1000, minute=5))
            assert r3.status_code == 200
            assert r3.json()["decision"] == "APPROVE"
            assert r3.json()["balance_after"] == 9000

            # Late seq 2 arrives -> 409 STALE_SEQ
            r2 = await client.post("/decide", json=_transfer("S-LATE", 2, amount=2000, minute=4))
            assert r2.status_code == 409
            assert r2.json() == {"error": "STALE_SEQ"}

            # Next valid seq 4 confirms balance was not touched by late seq 2
            r4 = await client.post("/decide", json=_transfer("S-LATE", 4, amount=500, minute=6))
            assert r4.status_code == 200
            assert r4.json()["balance_after"] == 8500

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 12. Unexpected JSON types and malformed event fields
# ---------------------------------------------------------------------------


def test_unexpected_json_types_and_malformed_fields() -> None:
    """
    Expected behavior:
    - Non-dict JSON payloads (list, string, number) -> 400 MALFORMED_JSON.
    - Boolean passed as int (seq: true, amount: true) -> 400 INVALID_FIELD.
    - Float passed as amount -> 400 INVALID_FIELD.
    - Zero/negative amount -> 400 INVALID_FIELD.
    - Timestamp missing timezone offset -> 400 INVALID_FIELD.
    - Invalid enum values (rail, verdict, customer.segment) -> 400 INVALID_FIELD.
    """

    async def _run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=_session_start("S-TYP"))).status_code == 200

            # Non-object JSON
            for body in ([1, 2, 3], "hello", 42):
                r = await client.post("/decide", json=body)
                assert r.status_code == 400
                assert r.json() == {"error": "MALFORMED_JSON"}

            # Bool as seq (Python isinstance(True, int) trap)
            bad_seq = _transfer("S-TYP", 2)
            bad_seq["seq"] = True
            r = await client.post("/decide", json=bad_seq)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Bool as amount
            bad_amt_bool = _transfer("S-TYP", 2)
            bad_amt_bool["amount"] = True
            r = await client.post("/decide", json=bad_amt_bool)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Float as amount
            bad_amt_float = _transfer("S-TYP", 2)
            bad_amt_float["amount"] = 100.5
            r = await client.post("/decide", json=bad_amt_float)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Zero amount
            bad_amt_zero = _transfer("S-TYP", 2)
            bad_amt_zero["amount"] = 0
            r = await client.post("/decide", json=bad_amt_zero)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Timestamp without timezone
            bad_ts = _transfer("S-TYP", 2)
            bad_ts["ts"] = "2026-12-10T22:05:00"
            r = await client.post("/decide", json=bad_ts)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Invalid rail
            bad_rail = _transfer("S-TYP", 2)
            bad_rail["rail"] = "SWIFT"
            r = await client.post("/decide", json=bad_rail)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

            # Invalid verdict
            bad_verdict = {
                "session_id": "S-TYP",
                "seq": 2,
                "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "ref_seq": 1,
                "verdict": "MAYBE",
            }
            r = await client.post("/decide", json=bad_verdict)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

    asyncio.run(_run())
