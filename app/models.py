from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

NON_MONEY_TYPES = frozenset({
    "SESSION_START",
    "SESSION_END",
    "RULES_UPDATE",
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "DEVICE_CHANGE",
    "LOGIN",
    "PASSWORD_RESET",
    "SIM_SWAP",
})

ALL_EVENT_TYPES = MONEY_TYPES | NON_MONEY_TYPES

RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})
SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
FRAUD_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})


@dataclass(frozen=True)
class RuleOutcome:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: RuleOutcome
    stop: bool


@dataclass(frozen=True)
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule] = field(default_factory=list)
