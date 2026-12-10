from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.bank import ACK_BODY, BankNightState
from app.rule_engine.compiler import CompilationError
from app.validation import (
    RequestValidationError,
    validate_envelope_and_type,
    validate_envelope_identity,
    validate_event_body,
)


def json_equal(a: Any, b: Any) -> bool:
    """Deep JSON equality with strict type checking (1 != True)."""
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        if len(a) != len(b):
            return False
        return all(k in b and json_equal(v, b[k]) for k, v in a.items())
    if type(a) is list:
        if len(a) != len(b):
            return False
        return all(json_equal(x, y) for x, y in zip(a, b))
    return a == b


@dataclass
class PendingEntry:
    payload: dict[str, Any]
    ts: datetime
    future: asyncio.Future[tuple[int, dict[str, Any]]]


class NightSession:
    def __init__(self, bank: BankNightState) -> None:
        self.bank = bank
        self.lock = asyncio.Lock()
        self.next_seq: int = 1
        self.stored_payloads: dict[int, dict[str, Any]] = {}
        self.stored_responses: dict[int, tuple[int, dict[str, Any]]] = {}
        self.pending: dict[int, PendingEntry] = {}
        self.gap_task: asyncio.Task[None] | None = None


class SessionManager:
    """Manages all isolated night sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, NightSession] = {}
        self._global_lock = asyncio.Lock()

    def _process_single(
        self, session: NightSession, seq: int, ts: datetime, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        try:
            body = session.bank.process_event(seq, ts, payload)
            res = (200, body)
        except CompilationError:
            res = (422, {"error": "COMPILATION_FAILED"})
        session.stored_payloads[seq] = payload
        session.stored_responses[seq] = res
        return res

    def _drain_pending(self, session: NightSession) -> None:
        while session.next_seq in session.pending:
            cur_seq = session.next_seq
            entry = session.pending.pop(cur_seq)
            res = self._process_single(session, cur_seq, entry.ts, entry.payload)
            if not entry.future.done():
                entry.future.set_result(res)
            session.next_seq += 1

    def _reset_gap_timer(self, session: NightSession) -> None:
        if session.gap_task is not None and not session.gap_task.done():
            session.gap_task.cancel()
            session.gap_task = None
        if session.pending:
            session.gap_task = asyncio.create_task(self._run_gap_timer(session))

    async def _run_gap_timer(self, session: NightSession) -> None:
        try:
            timeout_sec = session.bank.gap_timeout_ms / 1000.0
            while True:
                await asyncio.sleep(timeout_sec)
                async with session.lock:
                    if not session.pending:
                        session.gap_task = None
                        return
                    # Give up on missing next_seq
                    session.next_seq += 1
                    self._drain_pending(session)
                    if not session.pending:
                        session.gap_task = None
                        return
        except asyncio.CancelledError:
            return

    async def handle_event(self, payload: Any) -> tuple[int, dict[str, Any]]:
        session_id, seq = validate_envelope_identity(payload)
        raw_type = payload.get("type")

        if raw_type == "SESSION_START":
            async with self._global_lock:
                existing = self._sessions.get(session_id)
                if existing is not None:
                    async with existing.lock:
                        if seq in existing.stored_responses:
                            if json_equal(existing.stored_payloads[seq], payload):
                                return existing.stored_responses[seq]
                            raise RequestValidationError(409, "PAYLOAD_MISMATCH")
                        raise RequestValidationError(409, "STALE_SEQ")

                _, _, ev_type, ts = validate_envelope_and_type(payload)
                validate_event_body(payload, ev_type, None)
                bank = BankNightState(payload["config"])
                session = NightSession(bank)
                try:
                    bank.try_set_ruleset(payload["config"]["rules"])
                    res = (200, dict(ACK_BODY))
                except CompilationError:
                    res = (422, {"error": "COMPILATION_FAILED"})

                session.stored_payloads[seq] = payload
                session.stored_responses[seq] = res
                session.bank.processed_events[seq] = payload
                session.bank.history.append((seq, ts, payload))
                session.next_seq = seq + 1
                self._sessions[session_id] = session
                return res

        session = self._sessions.get(session_id)
        if session is None:
            # Still validate envelope/type so e.g. UNKNOWN_TYPE on unknown session or MISSING_FIELD works cleanly
            validate_envelope_and_type(payload)
            raise RequestValidationError(400, "UNKNOWN_SESSION")

        wait_future: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with session.lock:
            if seq in session.stored_responses:
                if json_equal(session.stored_payloads[seq], payload):
                    return session.stored_responses[seq]
                raise RequestValidationError(409, "PAYLOAD_MISMATCH")

            if seq in session.pending:
                if json_equal(session.pending[seq].payload, payload):
                    wait_future = session.pending[seq].future
                else:
                    raise RequestValidationError(409, "PAYLOAD_MISMATCH")
            else:
                _, _, ev_type, ts = validate_envelope_and_type(payload)
                validate_event_body(payload, ev_type, session.bank.known_accounts)

                if seq < session.next_seq:
                    raise RequestValidationError(409, "STALE_SEQ")

                if seq == session.next_seq:
                    res = self._process_single(session, seq, ts, payload)
                    session.next_seq += 1
                    self._drain_pending(session)
                    self._reset_gap_timer(session)
                    return res

                # seq > session.next_seq: buffer and wait
                loop = asyncio.get_running_loop()
                wait_future = loop.create_future()
                session.pending[seq] = PendingEntry(payload=payload, ts=ts, future=wait_future)
                if session.gap_task is None or session.gap_task.done():
                    session.gap_task = asyncio.create_task(self._run_gap_timer(session))

        assert wait_future is not None
        return await wait_future
