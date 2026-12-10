from __future__ import annotations

from datetime import datetime

from app.models import DHAKA_TZ
from app.rule_engine.compiler import compile_ruleset
from app.rule_engine.evaluator import eval_condition, evaluate_ruleset
from app.rule_engine.facts import FactResolver


def test_operators_strict_types_and_missing() -> None:
    event = {
        "type": "TRANSFER",
        "amount": 5000,
        "rail": "NPSB",
        "memo": "Invest Bonus",
        "geo": "Dhaka",
        "customer": {"id": "C-1", "home_geo": "Rajshahi", "avg_monthly_out": 2000},
        "counterparty": {"account_id": "X-1", "first_seen": None},
    }
    ts = datetime.fromisoformat("2026-12-10T23:15:00+06:00")
    resolver = FactResolver(event, ts, available_balance_before=10000, confirmed_fraud_payees=set(), history=[])

    # Boolean vs int strictness: counterparty.is_new is True, eq 1 must be False
    assert eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, resolver) is False
    # neq on missing fact must be False
    assert eval_condition({"fact": "event.merchant.category", "op": "neq", "value": "GROCERY"}, resolver) is False
    # not_in on missing fact must be False
    assert eval_condition({"fact": "event.merchant.category", "op": "not_in", "value": ["GROCERY"]}, resolver) is False
    # surrounding not turns False into True
    assert eval_condition({"not": {"fact": "event.merchant.category", "op": "not_in", "value": ["GROCERY"]}}, resolver) is True
    # is_missing on missing fact is True
    assert eval_condition({"fact": "event.merchant.category", "op": "is_missing", "value": None}, resolver) is True
    # contains_any case-insensitive
    assert eval_condition({"fact": "event.memo", "op": "contains_any", "value": ["bonus"]}, resolver) is True
    # built-in facts
    assert resolver.get("txn.hour") == 23
    assert resolver.get("txn.geo_is_home") is False
    assert resolver.get("txn.amount_pct_of_monthly_avg") == 250
    assert resolver.get("account.balance") == 10000


def test_compiler_and_priority_tiebreak() -> None:
    rs = compile_ruleset({
        "version": "V-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is more than 1000 Taka, then hold it for the analysts as card testing, and don't check any further rules.",
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 1000 Taka, then decline it as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "If the available balance is less than 999999 Taka, then decline it as account takeover, and don't check any further rules.",
            },
        ],
    })
    event = {"type": "CARD_TXN", "amount": 2000, "customer": {"id": "C-1", "avg_monthly_out": 1000}}
    ts = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
    resolver = FactResolver(event, ts, available_balance_before=5000, confirmed_fraud_payees=set(), history=[])
    decision, reasons, matched, freeze, facts = evaluate_ruleset(rs, resolver)

    # R-A runs before R-B (same priority 10, "R-A" < "R-B")
    assert matched == ["R-A", "R-B"]
    # DECLINE > HOLD
    assert decision == "DECLINE"
    assert reasons == ["MULE_ACTIVITY", "CARD_TESTING"]
    assert freeze is False
    # R-DISABLED's account.balance must NOT be in facts; event.amount must NOT be in facts
    assert facts == {}


def test_compiler_conventions_and_unknown_fact() -> None:
    rs = compile_ruleset({
        "version": "V-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-UNKNOWN",
                "priority": 1,
                "enabled": True,
                "text": "If the risk score is 80 or more, then decline it as card testing, and don't check any further rules.",
            },
            {
                "id": "R-SCAM",
                "priority": 2,
                "enabled": True,
                "text": 'If both the customer is aged 60 or more and the memo contains any of these, ignoring case: "invest", "urgent", then hold it for the analysts as a social engineering scam, and keep checking the rest.',
            },
            {
                "id": "R-NOT",
                "priority": 3,
                "enabled": True,
                "text": 'If it is not the case that the merchant\'s country is none of these: "BD", then approve it with no fraud reason, and keep checking the rest.',
            },
        ],
    })
    event = {
        "type": "TRANSFER",
        "amount": 1000,
        "memo": "URGENT help",
        "customer": {"id": "C-1", "age_band": "60+", "segment": "ELDERLY", "avg_monthly_out": 1000},
    }
    ts = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
    resolver = FactResolver(event, ts, available_balance_before=5000, confirmed_fraud_payees=set(), history=[])
    decision, reasons, matched, freeze, facts = evaluate_ruleset(rs, resolver)

    # R-UNKNOWN is False (unknown fact is missing); R-SCAM matches; R-NOT has missing merchant.country -> not_in is False -> not(False) is True!
    assert matched == ["R-SCAM", "R-NOT"]
    assert decision == "HOLD"
    assert reasons == ["SOCIAL_ENGINEERING_SCAM"]
    assert facts == {}


def test_official_r1_and_r2_ast_and_spoken_groups() -> None:
    import json
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    r1 = compile_ruleset(fixture["deliveries"][0]["event"]["config"]["rules"])
    r2 = compile_ruleset(fixture["deliveries"][4]["event"]["rules"])

    expected_ato_02_when = {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }
    assert r1.rules[0].when == expected_ato_02_when
    assert r1.rules[0].then.decision == "DECLINE"
    assert r1.rules[0].then.reason == "ACCOUNT_TAKEOVER"
    assert r1.rules[0].then.freeze is True
    assert r1.rules[0].stop is True

    assert r2.rules[0].when == expected_ato_02_when
    assert r2.rules[0].then.decision == "DECLINE"
    assert r2.rules[0].then.reason == "ACCOUNT_TAKEOVER"
    assert r2.rules[0].then.freeze is True
    assert r2.rules[0].stop is True

    assert r2.rules[1].when == {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }
    assert r2.rules[1].then.decision == "HOLD"
    assert r2.rules[1].then.reason == "ACCOUNT_TAKEOVER"
    assert r2.rules[1].then.freeze is False
    assert r2.rules[1].stop is False

    # Test quoted commas and 'all of these:' with contains_any
    r_quoted = compile_ruleset({
        "version": "V-Q",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-Q",
                "priority": 1,
                "enabled": True,
                "text": 'If all of these: the memo contains any of these, ignoring case: "a, b", "c", and the amount is 100 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.',
            }
        ],
    })
    assert r_quoted.rules[0].when == {
        "all": [
            {"fact": "event.memo", "op": "contains_any", "value": ["a, b", "c"]},
            {"fact": "event.amount", "op": "gte", "value": 100},
        ]
    }


def test_compiler_groups_parens_lists_and_is_equality() -> None:
    rs = compile_ruleset({
        "version": "V-SYNTAX",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 1,
                "enabled": True,
                "text": 'If all of these: the amount is 50000 or more, the memo is missing or null, and the merchant\'s category is one of: "blocked", "suspicious", then hold it for the analysts as card testing, and keep checking the rest.',
            },
            {
                "id": "R-2",
                "priority": 2,
                "enabled": True,
                "text": "If (either the amount is 50000 or more or the memo is missing or null) and both whether the payee is new is false and this transfer's rail is NPSB, then decline it as mule activity, and don't check any further rules.",
            },
        ],
    })

    assert rs.rules[0].when == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.memo", "op": "is_missing", "value": None},
            {"fact": "event.merchant.category", "op": "in", "value": ["blocked", "suspicious"]},
        ]
    }

    assert rs.rules[1].when == {
        "all": [
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "event.memo", "op": "is_missing", "value": None},
                ]
            },
            {
                "all": [
                    {"fact": "counterparty.is_new", "op": "eq", "value": False},
                    {"fact": "event.rail", "op": "eq", "value": "NPSB"},
                ]
            },
        ]
    }



