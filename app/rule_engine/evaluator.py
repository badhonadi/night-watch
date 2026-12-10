from __future__ import annotations

import unicodedata
from typing import Any

from app.models import CompiledRuleset, RuleOutcome
from app.rule_engine.facts import FactResolver
from app.rule_engine.keywords import GRADED_FACT_KEYWORDS


def collect_graded_facts(condition: dict[str, Any], out: set[str]) -> None:
    if "fact" in condition:
        fact_name = condition["fact"]
        if fact_name in GRADED_FACT_KEYWORDS:
            out.add(fact_name)
    elif "all" in condition:
        for child in condition["all"]:
            collect_graded_facts(child, out)
    elif "any" in condition:
        for child in condition["any"]:
            collect_graded_facts(child, out)
    elif "not" in condition:
        collect_graded_facts(condition["not"], out)


def eval_condition(condition: dict[str, Any], resolver: FactResolver) -> bool:
    if "all" in condition:
        return all(eval_condition(c, resolver) for c in condition["all"])
    if "any" in condition:
        return any(eval_condition(c, resolver) for c in condition["any"])
    if "not" in condition:
        return not eval_condition(condition["not"], resolver)

    fact_name = condition["fact"]
    op = condition["op"]
    target = condition.get("value")

    val = resolver.get(fact_name)

    if op == "is_missing":
        return val is None

    if val is None:
        return False

    if op == "eq":
        return type(val) is type(target) and val == target
    if op == "neq":
        return type(val) is type(target) and val != target

    if op in ("gt", "gte", "lt", "lte"):
        if type(val) is not int or type(target) is not int:
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target

    if op == "in":
        if type(target) is not list:
            return False
        return any(type(val) is type(item) and val == item for item in target)

    if op == "not_in":
        if type(target) is not list:
            return False
        return not any(type(val) is type(item) and val == item for item in target)

    if op == "contains_any":
        if type(val) is not str or type(target) is not list:
            return False
        norm_val = unicodedata.normalize("NFC", val).lower()
        for item in target:
            if type(item) is str:
                norm_item = unicodedata.normalize("NFC", item).lower()
                if norm_item in norm_val:
                    return True
        return False

    return False


_DECISION_RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def evaluate_ruleset(
    ruleset: CompiledRuleset, resolver: FactResolver
) -> tuple[str, list[str], list[str], bool, dict[str, Any]]:
    """
    Evaluate all enabled rules in (priority, id) order.
    Returns (decision, reason_codes, matched_rules, any_freeze, facts_dict).
    """
    enabled_rules = sorted(
        (r for r in ruleset.rules if r.enabled),
        key=lambda r: (r.priority, r.id),
    )

    graded_keys: set[str] = set()
    for r in enabled_rules:
        collect_graded_facts(r.when, graded_keys)

    facts_dict: dict[str, Any] = {}
    for kw in sorted(graded_keys):
        facts_dict[kw] = resolver.get(kw)

    matched_rules: list[str] = []
    matched_outcomes: list[RuleOutcome] = []

    for r in enabled_rules:
        if eval_condition(r.when, resolver):
            matched_rules.append(r.id)
            matched_outcomes.append(r.then)
            if r.stop:
                break

    if not matched_outcomes:
        return (
            ruleset.default_decision,
            [ruleset.default_reason],
            [],
            False,
            facts_dict,
        )

    final_decision = max(matched_outcomes, key=lambda o: _DECISION_RANK[o.decision]).decision

    reasons: list[str] = []
    seen_reasons: set[str] = set()
    for o in matched_outcomes:
        if o.reason != "NONE" and o.reason not in seen_reasons:
            seen_reasons.add(o.reason)
            reasons.append(o.reason)
    if not reasons:
        reasons = ["NONE"]

    any_freeze = final_decision == "DECLINE" and any(
        o.decision == "DECLINE" and o.freeze for o in matched_outcomes
    )

    return final_decision, reasons, matched_rules, any_freeze, facts_dict
