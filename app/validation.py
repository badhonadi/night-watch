from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.models import (
    AGE_BANDS,
    ALL_EVENT_TYPES,
    ENTRY_MODES,
    MONEY_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
)


class RequestValidationError(Exception):
    def __init__(self, status_code: int, error_code: str) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(error_code)


_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_strict_int(val: Any) -> bool:
    return type(val) is int


def is_strict_str(val: Any) -> bool:
    return type(val) is str


def is_strict_bool(val: Any) -> bool:
    return type(val) is bool


def parse_timestamp(val: Any) -> datetime:
    if not is_strict_str(val) or not _TS_RE.match(val):
        raise RequestValidationError(400, "INVALID_FIELD")
    try:
        dt = datetime.fromisoformat(val)
    except ValueError as exc:
        raise RequestValidationError(400, "INVALID_FIELD") from exc
    if dt.tzinfo is None:
        raise RequestValidationError(400, "INVALID_FIELD")
    return dt


def parse_date_str(val: Any) -> date:
    if not is_strict_str(val) or not _DATE_RE.match(val):
        raise RequestValidationError(400, "INVALID_FIELD")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise RequestValidationError(400, "INVALID_FIELD") from exc


def _require_key(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise RequestValidationError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str) -> str:
    val = _require_key(obj, key)
    if not is_strict_str(val):
        raise RequestValidationError(400, "INVALID_FIELD")
    return val


def _require_int(obj: dict[str, Any], key: str, *, min_val: int | None = None) -> int:
    val = _require_key(obj, key)
    if not is_strict_int(val):
        raise RequestValidationError(400, "INVALID_FIELD")
    if min_val is not None and val < min_val:
        raise RequestValidationError(400, "INVALID_FIELD")
    return val


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = _require_key(obj, key)
    if not is_strict_bool(val):
        raise RequestValidationError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_key(obj, key)
    if type(val) is not dict:
        raise RequestValidationError(400, "INVALID_FIELD")
    return val


def _validate_customer(obj: dict[str, Any]) -> None:
    cust = _require_dict(obj, "customer")
    _require_str(cust, "id")
    seg = _require_str(cust, "segment")
    if seg not in SEGMENTS:
        raise RequestValidationError(400, "INVALID_FIELD")
    age = _require_str(cust, "age_band")
    if age not in AGE_BANDS:
        raise RequestValidationError(400, "INVALID_FIELD")
    _require_int(cust, "account_age_days", min_val=0)
    _require_int(cust, "last_active_days", min_val=0)
    _require_int(cust, "avg_monthly_out", min_val=0)
    _require_str(cust, "home_geo")


def _validate_counterparty(obj: dict[str, Any]) -> None:
    cp = _require_dict(obj, "counterparty")
    _require_str(cp, "account_id")
    _require_str(cp, "bank")
    _require_str(cp, "name")
    if "first_seen" not in cp:
        raise RequestValidationError(400, "MISSING_FIELD")
    if cp["first_seen"] is not None:
        parse_date_str(cp["first_seen"])


def _validate_beneficiary(obj: dict[str, Any]) -> None:
    ben = _require_dict(obj, "beneficiary")
    _require_str(ben, "account_id")
    _require_str(ben, "bank")
    _require_str(ben, "name")


def _validate_merchant(obj: dict[str, Any]) -> None:
    merch = _require_dict(obj, "merchant")
    _require_str(merch, "id")
    _require_str(merch, "category")
    _require_str(merch, "country")


def _validate_config(obj: dict[str, Any]) -> None:
    cfg = _require_dict(obj, "config")
    parse_timestamp(_require_key(cfg, "night_start"))
    parse_timestamp(_require_key(cfg, "night_end"))
    _require_int(cfg, "hold_capacity_per_hour", min_val=0)
    _require_int(cfg, "gap_timeout_ms", min_val=0)
    accounts = _require_key(cfg, "accounts")
    if type(accounts) is not list:
        raise RequestValidationError(400, "INVALID_FIELD")
    for acc in accounts:
        if type(acc) is not dict:
            raise RequestValidationError(400, "INVALID_FIELD")
        _require_str(acc, "account_id")
        _require_str(acc, "customer_id")
        _require_int(acc, "balance", min_val=0)
    _require_dict(cfg, "rules")


def validate_envelope_identity(payload: Any) -> tuple[str, int]:
    """Validate minimal envelope identity (JSON object, session_id, seq)."""
    if type(payload) is not dict:
        raise RequestValidationError(400, "MALFORMED_JSON")
    session_id = _require_str(payload, "session_id")
    seq = _require_int(payload, "seq", min_val=1)
    return session_id, seq


def validate_envelope_and_type(payload: Any) -> tuple[str, int, str, datetime]:
    """Validate JSON object, envelope fields, and event type. Returns (session_id, seq, type, ts)."""
    if type(payload) is not dict:
        raise RequestValidationError(400, "MALFORMED_JSON")

    session_id = _require_str(payload, "session_id")
    seq = _require_int(payload, "seq", min_val=1)
    ev_type = _require_str(payload, "type")
    if ev_type not in ALL_EVENT_TYPES:
        raise RequestValidationError(400, "UNKNOWN_TYPE")

    ts = parse_timestamp(_require_key(payload, "ts"))
    parse_timestamp(_require_key(payload, "received_at"))
    return session_id, seq, ev_type, ts


def validate_event_body(payload: dict[str, Any], ev_type: str, known_accounts: set[str] | None) -> None:
    """Validate type-specific fields and account existence."""
    if ev_type == "SESSION_START":
        _validate_config(payload)
        return
    if ev_type == "SESSION_END":
        return
    if ev_type == "RULES_UPDATE":
        _require_dict(payload, "rules")
        return
    if ev_type == "ANALYST_VERDICT":
        _require_int(payload, "ref_seq", min_val=1)
        verdict = _require_str(payload, "verdict")
        if verdict not in VERDICTS:
            raise RequestValidationError(400, "INVALID_FIELD")
        return

    # All remaining events require customer
    _validate_customer(payload)

    if ev_type == "SIM_SWAP":
        return
    if ev_type == "LOGIN":
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _require_bool(payload, "success")
        return
    if ev_type == "DEVICE_CHANGE":
        _require_str(payload, "old_device_id")
        _require_str(payload, "new_device_id")
        return
    if ev_type == "PASSWORD_RESET":
        _require_str(payload, "device_id")
        _require_str(payload, "method")
        return
    if ev_type == "BENEFICIARY_ADD":
        _validate_beneficiary(payload)
        return

    # Money events
    if ev_type in MONEY_TYPES:
        acc_id = _require_str(payload, "account_id")
        _require_int(payload, "amount", min_val=1)

        if known_accounts is not None and acc_id not in known_accounts:
            raise RequestValidationError(400, "UNKNOWN_ACCOUNT")

        if ev_type == "SALARY_CREDIT":
            _require_str(payload, "source")
        elif ev_type == "REMITTANCE_IN":
            _require_str(payload, "source_country")
        elif ev_type == "BILL_PAY":
            _require_str(payload, "biller_category")
        elif ev_type == "CARD_TXN":
            _require_str(payload, "card_id")
            _validate_merchant(payload)
            entry_mode = _require_str(payload, "entry_mode")
            if entry_mode not in ENTRY_MODES:
                raise RequestValidationError(400, "INVALID_FIELD")
        elif ev_type == "MFS_CASHOUT":
            _require_str(payload, "agent_id")
            _require_str(payload, "geo")
            if "memo" in payload and payload["memo"] is not None and not is_strict_str(payload["memo"]):
                raise RequestValidationError(400, "INVALID_FIELD")
        elif ev_type == "TRANSFER":
            rail = _require_str(payload, "rail")
            if rail not in RAILS:
                raise RequestValidationError(400, "INVALID_FIELD")
            _require_str(payload, "device_id")
            _require_str(payload, "geo")
            _validate_counterparty(payload)
            if "memo" in payload and payload["memo"] is not None and not is_strict_str(payload["memo"]):
                raise RequestValidationError(400, "INVALID_FIELD")
            if rail == "INTERNAL" and known_accounts is not None:
                cp_acc = payload["counterparty"]["account_id"]
                if cp_acc not in known_accounts:
                    raise RequestValidationError(400, "UNKNOWN_ACCOUNT")
