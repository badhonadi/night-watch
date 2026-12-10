from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.models import (
    DHAKA_TZ,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    CompiledRuleset,
)
from app.rule_engine.compiler import compile_ruleset
from app.rule_engine.evaluator import evaluate_ruleset
from app.rule_engine.facts import FactResolver

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


@dataclass
class OpenHold:
    account_id: str
    amount: int
    is_internal: bool
    cp_account_id: str | None


class BankNightState:
    """Isolated state for a single simulated night (session_id)."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.hold_capacity_per_hour: int = config["hold_capacity_per_hour"]
        self.gap_timeout_ms: int = config["gap_timeout_ms"]
        self.balances: dict[str, int] = {
            acc["account_id"]: acc["balance"] for acc in config["accounts"]
        }
        self.known_accounts: set[str] = set(self.balances.keys())
        self.frozen_accounts: set[str] = set()
        self.holds_per_hour: dict[tuple[date, int], int] = defaultdict(int)
        self.open_holds: dict[int, OpenHold] = {}
        self.confirmed_fraud_payees: set[str] = set()
        self.processed_events: dict[int, dict[str, Any]] = {}
        self.history: list[tuple[int, datetime, dict[str, Any]]] = []

        # Default fallback ruleset if SESSION_START compilation fails
        rules_cfg = config["rules"]
        self.ruleset: CompiledRuleset = CompiledRuleset(
            version=rules_cfg["version"],
            default_decision=rules_cfg["default"]["decision"],
            default_reason=rules_cfg["default"]["reason"],
            rules=[],
        )

    def try_set_ruleset(self, rules_dict: dict[str, Any]) -> None:
        """Compile and install a new ruleset. Raises CompilationError on failure."""
        compiled = compile_ruleset(rules_dict)
        self.ruleset = compiled

    def process_event(self, seq: int, ts: datetime, event: dict[str, Any]) -> dict[str, Any]:
        """Process a valid, in-order event and return the HTTP 200 response body."""
        ev_type = event["type"]

        if ev_type == "RULES_UPDATE":
            self.try_set_ruleset(event["rules"])
            self.processed_events[seq] = event
            self.history.append((seq, ts, event))
            return dict(ACK_BODY)

        if ev_type == "ANALYST_VERDICT":
            ref_seq = event["ref_seq"]
            verdict = event["verdict"]
            if ref_seq in self.open_holds:
                hold = self.open_holds.pop(ref_seq)
                if verdict == "FRAUD":
                    self.balances[hold.account_id] += hold.amount
                else:
                    if hold.is_internal and hold.cp_account_id is not None:
                        self.balances[hold.cp_account_id] += hold.amount
            if verdict == "FRAUD" and ref_seq in self.processed_events:
                ref_ev = self.processed_events[ref_seq]
                if ref_ev.get("type") == "TRANSFER":
                    cp_acc = ref_ev["counterparty"]["account_id"]
                    self.confirmed_fraud_payees.add(cp_acc)

            self.processed_events[seq] = event
            self.history.append((seq, ts, event))
            return dict(ACK_BODY)

        if ev_type in MONEY_IN_TYPES:
            acc_id = event["account_id"]
            amount = event["amount"]
            self.balances[acc_id] += amount
            bal_after = self.balances[acc_id]
            self.processed_events[seq] = event
            self.history.append((seq, ts, event))
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": f"APPROVE {ev_type} of {amount} Taka credited to {acc_id}; balance_after={bal_after}.",
            }

        if ev_type in MONEY_OUT_TYPES:
            acc_id = event["account_id"]
            amount = event["amount"]
            avail = self.balances[acc_id]

            # Step 2: Frozen account
            if acc_id in self.frozen_accounts:
                self.processed_events[seq] = event
                self.history.append((seq, ts, event))
                return {
                    "decision": "DECLINE",
                    "reason_codes": ["ACCOUNT_FROZEN"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": avail,
                    "explanation": f"DECLINE {ev_type} of {amount} Taka: account {acc_id} is frozen.",
                }

            # Step 3: Funds
            if avail < amount:
                self.processed_events[seq] = event
                self.history.append((seq, ts, event))
                return {
                    "decision": "DECLINE",
                    "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": avail,
                    "explanation": f"DECLINE {ev_type} of {amount} Taka: available balance {avail} is below {amount}.",
                }

            # Step 4: Rule engine
            resolver = FactResolver(
                event=event,
                event_ts=ts,
                available_balance_before=avail,
                confirmed_fraud_payees=self.confirmed_fraud_payees,
                history=self.history,
            )
            decision, reason_codes, matched_rules, any_freeze, facts_dict = evaluate_ruleset(
                self.ruleset, resolver
            )

            # Step 5: Hold capacity
            if decision == "HOLD":
                ts_dhaka = ts.astimezone(DHAKA_TZ)
                hour_key = (ts_dhaka.date(), ts_dhaka.hour)
                if self.holds_per_hour[hour_key] >= self.hold_capacity_per_hour:
                    decision = "APPROVE"
                    reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                else:
                    self.holds_per_hour[hour_key] += 1

            # Step 6: Freeze
            actions: list[dict[str, str]] = []
            if decision == "DECLINE" and any_freeze:
                actions = [{"type": "FREEZE", "account_id": acc_id}]
                self.frozen_accounts.add(acc_id)

            # Step 7: Apply & store
            if decision == "APPROVE":
                self.balances[acc_id] -= amount
                if ev_type == "TRANSFER" and event.get("rail") == "INTERNAL":
                    cp_acc = event["counterparty"]["account_id"]
                    self.balances[cp_acc] += amount
            elif decision == "HOLD":
                self.balances[acc_id] -= amount
                is_internal = ev_type == "TRANSFER" and event.get("rail") == "INTERNAL"
                cp_acc = event["counterparty"]["account_id"] if ev_type == "TRANSFER" else None
                self.open_holds[seq] = OpenHold(
                    account_id=acc_id,
                    amount=amount,
                    is_internal=is_internal,
                    cp_account_id=cp_acc,
                )

            bal_after = self.balances[acc_id]
            self.processed_events[seq] = event
            self.history.append((seq, ts, event))

            facts_summary = ", ".join(
                f"{k}={'null' if v is None else ('true' if v is True else ('false' if v is False else v))}"
                for k, v in facts_dict.items()
            )
            rules_str = ",".join(matched_rules) if matched_rules else "default"
            reasons_str = ",".join(reason_codes)
            explanation = (
                f"{decision} by {rules_str} ({reasons_str}); facts: {facts_summary}."
                if facts_summary
                else f"{decision} by {rules_str} ({reasons_str})."
            )

            return {
                "decision": decision,
                "reason_codes": reason_codes,
                "matched_rules": matched_rules,
                "actions": actions,
                "balance_after": bal_after,
                "facts": facts_dict,
                "explanation": explanation,
            }

        # All other non-money events (SESSION_END, LOGIN, SIM_SWAP, DEVICE_CHANGE, PASSWORD_RESET, BENEFICIARY_ADD)
        self.processed_events[seq] = event
        self.history.append((seq, ts, event))
        return dict(ACK_BODY)
