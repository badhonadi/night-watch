from __future__ import annotations

import re
from typing import Any

from app.models import CompiledRule, CompiledRuleset, RuleOutcome
from app.rule_engine.keywords import ALL_KNOWN_FACTS


class CompilationError(Exception):
    pass


# ---------------------------------------------------------------------------
# Outcome parsing
# ---------------------------------------------------------------------------

_REASON_MAP: list[tuple[str, str]] = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]


def _extract_outcome_and_condition(text: str) -> tuple[str, RuleOutcome, bool]:
    """
    Split a rule's English text into (condition_text, RuleOutcome, stop_bool).
    Supports:
    - "If <cond>, then <outcome>."
    - "<outcome_head> when/if <cond>. <stop_tail>"
    """
    raw = text.strip()
    lower = raw.lower()

    # Extract stop flag from anywhere in the outcome / tail
    stop: bool | None = None
    if re.search(r"\b(?:don't|do not)\s+check\s+any\s+further\s+rules\b", lower):
        stop = True
    elif re.search(r"\bkeep\s+checking\s+the\s+rest\b", lower):
        stop = False

    if stop is None:
        raise CompilationError(f"Missing stop flag in rule: {text}")

    # Determine decision & reason & freeze from the outcome part
    # Pattern A: "If <cond>, then <outcome>" (or "When <cond>, <outcome>")
    m_if_then = re.match(r"^(?:if|when)\s+(.+?),\s*then\s+(.+)$", raw, flags=re.IGNORECASE | re.DOTALL)
    if m_if_then:
        cond_text = m_if_then.group(1).strip()
        outcome_text = m_if_then.group(2).strip()
    else:
        # Pattern B: "<outcome> when/if <cond>. <stop sentence>"
        # First strip trailing stop sentence if present
        cleaned = re.sub(
            r"\.\s*(?:once\s+that\s+matches,\s*)?(?:don't|do not)\s+check\s+any\s+further\s+rules\.?$",
            "",
            raw,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\.\s*(?:once\s+that\s+matches,\s*)?keep\s+checking\s+the\s+rest\.?$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        m_out_first = re.match(
            r"^((?:approve|hold|decline)\s+it\b.+?)\s+(?:when|if)\s+(.+)$",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if m_out_first:
            outcome_text = m_out_first.group(1).strip() + " " + raw
            cond_text = m_out_first.group(2).strip().rstrip(".")
        else:
            # Fallback: try splitting on ", then " or ", approve/hold/decline it"
            m_comma = re.match(
                r"^(?:if\s+)?(.+?),\s*((?:approve|hold|decline)\s+it\b.+)$",
                raw,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if not m_comma:
                raise CompilationError(f"Cannot separate condition and outcome in: {text}")
            cond_text = m_comma.group(1).strip()
            outcome_text = m_comma.group(2).strip()

    out_lower = outcome_text.lower()

    decision: str | None = None
    if re.search(r"\bdecline\s+it\b", out_lower):
        decision = "DECLINE"
    elif re.search(r"\bhold\s+it\b", out_lower):
        decision = "HOLD"
    elif re.search(r"\bapprove\s+it\b", out_lower):
        decision = "APPROVE"
    if decision is None:
        raise CompilationError(f"Cannot determine decision in: {outcome_text}")

    reason: str | None = None
    for phrase, code in _REASON_MAP:
        if phrase in out_lower:
            reason = code
            break
    if reason is None:
        raise CompilationError(f"Cannot determine reason in: {outcome_text}")

    freeze = decision == "DECLINE" and ("freeze the account" in out_lower)
    return cond_text, RuleOutcome(decision=decision, reason=reason, freeze=freeze), stop


# ---------------------------------------------------------------------------
# String literal masking
# ---------------------------------------------------------------------------

def _mask_quotes(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings with __Q0__, __Q1__, ..."""
    literals: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(literals)
        literals.append(m.group(1))
        return f"__Q{idx}__"

    masked = re.sub(r'"([^"]*)"', _repl, text)
    return masked, literals


def _unmask_value(token: str, literals: list[str]) -> Any:
    t = token.strip().rstrip(".,;")
    m_str = re.match(r"^(?:the\s+string\s+)?__Q(\d+)__$", t, flags=re.IGNORECASE)
    if m_str:
        return literals[int(m_str.group(1))]
    m_num = re.match(r"^(?:the\s+number\s+)?(-?\d+)$", t, flags=re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))
    tl = t.lower()
    if tl == "true":
        return True
    if tl == "false":
        return False
    if tl == "null":
        return None
    # Enum plain words
    enum_map = {
        "npsb": "NPSB",
        "beftn": "BEFTN",
        "rtgs": "RTGS",
        "internal": "INTERNAL",
        "online": "ONLINE",
        "pos": "POS",
        "fraud": "FRAUD",
        "legit": "LEGIT",
        "student": "STUDENT",
        "salaried": "SALARIED",
        "business": "BUSINESS",
        "elderly": "ELDERLY",
        "elderly customers": "ELDERLY",
        "expat_family": "EXPAT_FAMILY",
        "expat family": "EXPAT_FAMILY",
        "general": "GENERAL",
        "18-25": "18-25",
        "26-35": "26-35",
        "36-45": "36-45",
        "46-59": "46-59",
        "60+": "60+",
        "aged 60 or more": "60+",
        "login": "LOGIN",
        "device change": "DEVICE_CHANGE",
        "sim swap": "SIM_SWAP",
        "password reset": "PASSWORD_RESET",
        "beneficiary add": "BENEFICIARY_ADD",
        "transfer": "TRANSFER",
        "mfs cash-out": "MFS_CASHOUT",
        "card payment": "CARD_TXN",
        "bill payment": "BILL_PAY",
        "salary credit": "SALARY_CREDIT",
        "incoming remittance": "REMITTANCE_IN",
        "analyst verdict": "ANALYST_VERDICT",
    }
    if tl in enum_map:
        return enum_map[tl]
    # Check if uppercase enum directly
    if t.upper() in {
        "NPSB", "BEFTN", "RTGS", "INTERNAL", "ONLINE", "POS", "FRAUD", "LEGIT",
        "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
        "LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD",
        "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT",
        "REMITTANCE_IN", "ANALYST_VERDICT",
    }:
        return t.upper()
    return t


# ---------------------------------------------------------------------------
# Condition AST parser
# ---------------------------------------------------------------------------

def _split_top_level(text: str, sep_words: tuple[str, ...]) -> list[str]:
    """
    Split text by top-level conjunctions ('and', 'or') respecting parentheticals
    and 'both ... and ...' / 'either ... or ...' pairs.
    """
    parts: list[str] = []
    buf: list[str] = []
    depth_paren = 0
    depth_pair = 0  # tracks both/either

    tokens = re.split(r"(\s+|,|\(|\))", text)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "(":
            depth_paren += 1
            buf.append(tok)
        elif tok == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(tok)
        else:
            tl = tok.lower()
            if depth_paren == 0:
                # Check "X or more", "X or less", "missing or null" before pair/split handling
                if tl == "or":
                    next_non_ws = ""
                    for j in range(i + 1, len(tokens)):
                        if tokens[j].strip() and tokens[j] != ",":
                            next_non_ws = tokens[j].lower()
                            break
                    if next_non_ws in ("more", "less", "null"):
                        buf.append(tok)
                        i += 1
                        continue

                if tl == "both":
                    # Only treat "both" as a pair opener if not "both of"
                    next_non_ws = ""
                    for j in range(i + 1, len(tokens)):
                        if tokens[j].strip() and tokens[j] != ",":
                            next_non_ws = tokens[j].lower()
                            break
                    if next_non_ws != "of":
                        depth_pair += 1
                    buf.append(tok)
                elif tl == "either":
                    depth_pair += 1
                    buf.append(tok)
                elif tl in ("and", "or") and depth_pair > 0:
                    depth_pair -= 1
                    buf.append(tok)
                elif tl in sep_words and depth_pair == 0:
                    part = "".join(buf).strip().strip(",").strip()
                    if part:
                        parts.append(part)
                    buf = []
                else:
                    buf.append(tok)
            else:
                buf.append(tok)
        i += 1
    last = "".join(buf).strip().strip(",").strip()
    if last:
        parts.append(last)
    return parts


def _split_group_items(inner: str) -> list[str]:
    """
    Split a spoken list ('all of these: A, B, and C' / 'three things come together: A, B, and C')
    on top-level ',', 'and', 'or', while preserving 'X or more/less', 'missing or null',
    'both...and', 'either...or', parentheticals, and list-operator values.
    """
    parts: list[str] = []
    buf: list[str] = []
    depth_paren = 0
    depth_pair = 0

    tokens = re.split(r"(\s+|,|\(|\))", inner)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "(":
            depth_paren += 1
            buf.append(tok)
        elif tok == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(tok)
        else:
            tl = tok.lower()
            if depth_paren == 0:
                if tl == "or":
                    next_non_ws = ""
                    for j in range(i + 1, len(tokens)):
                        if tokens[j].strip() and tokens[j] != ",":
                            next_non_ws = tokens[j].lower()
                            break
                    if next_non_ws in ("more", "less", "null"):
                        buf.append(tok)
                        i += 1
                        continue

                if tl == "both":
                    next_non_ws = ""
                    for j in range(i + 1, len(tokens)):
                        if tokens[j].strip() and tokens[j] != ",":
                            next_non_ws = tokens[j].lower()
                            break
                    if next_non_ws != "of":
                        depth_pair += 1
                    buf.append(tok)
                elif tl == "either":
                    depth_pair += 1
                    buf.append(tok)
                elif tl in ("and", "or") and depth_pair > 0:
                    depth_pair -= 1
                    buf.append(tok)
                elif tl in ("and", "or") and depth_pair == 0:
                    part = "".join(buf).strip().strip(",").strip()
                    if part:
                        parts.append(part)
                    buf = []
                elif tok == "," and depth_pair == 0:
                    cur_text = "".join(buf).lower()
                    in_list_op = (
                        "contains any of these" in cur_text
                        or "is one of" in cur_text
                        or "is none of" in cur_text
                    )
                    next_non_ws = ""
                    for j in range(i + 1, len(tokens)):
                        if tokens[j].strip():
                            next_non_ws = tokens[j].lower()
                            break
                    # Don't split ', ignoring case:' or list items inside 'is one of: "a", "b"'
                    if in_list_op and (
                        next_non_ws == "ignoring"
                        or next_non_ws.startswith("__q")
                        or next_non_ws.lstrip("-").isdigit()
                        or next_non_ws in {
                            "npsb", "beftn", "rtgs", "internal", "online", "pos",
                            "fraud", "legit", "student", "salaried", "business",
                            "elderly", "general", "18-25", "26-35", "36-45", "46-59", "60+",
                        }
                    ):
                        buf.append(tok)
                    elif next_non_ws in ("and", "or"):
                        # Let the upcoming 'and'/'or' perform the split cleanly
                        pass
                    else:
                        part = "".join(buf).strip().strip(",").strip()
                        if part:
                            parts.append(part)
                        buf = []
                else:
                    buf.append(tok)
            else:
                buf.append(tok)
        i += 1
    last = "".join(buf).strip().strip(",").strip()
    if last:
        parts.append(last)
    return parts


def _strip_outer_parens(s: str) -> str:
    while len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth = 0
        matched = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    matched = False
                    break
        if matched and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def _parse_condition(text: str, literals: list[str]) -> dict[str, Any]:
    s = _strip_outer_parens(text.strip().rstrip(".").strip())
    sl = s.lower()

    # Empty list of conditions
    if "empty list of conditions" in sl:
        if "any" in sl:
            return {"any": []}
        return {"all": []}

    # Strip leading "on top of both of those" / "on top of that"
    s = re.sub(r"^(?:and\s+)?on\s+top\s+of\s+(?:both\s+of\s+those|that)\s*,?\s*", "", s, flags=re.IGNORECASE).strip()
    sl = s.lower()

    # "it is not the case that ..."
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"not": _parse_condition(m_not.group(1), literals)}

    # "all of these: ..." / "any one of these: ..." / "three things: ..."
    m_group = re.match(
        r"^(all\s+of\s+these|any\s+(?:one\s+)?of\s+these|(?:two|three|four|five|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_group:
        kind = "any" if "any" in m_group.group(1).lower() else "all"
        inner = m_group.group(2)
        children = _split_group_items(inner)
        return {kind: [_parse_condition(c, literals) for c in children]}

    # Check top-level "and"
    and_parts = _split_top_level(s, ("and",))
    if len(and_parts) > 1:
        return {"all": [_parse_condition(p, literals) for p in and_parts]}

    # Check top-level "or"
    or_parts = _split_top_level(s, ("or",))
    if len(or_parts) > 1:
        return {"any": [_parse_condition(p, literals) for p in or_parts]}

    # "both A and B"
    m_both = re.match(r"^both\s+(.+)$", s, flags=re.IGNORECASE)
    if m_both:
        parts = _split_top_level(m_both.group(1), ("and",))
        if len(parts) > 1:
            return {"all": [_parse_condition(p, literals) for p in parts]}

    # "either A or B"
    m_either = re.match(r"^either\s+(.+)$", s, flags=re.IGNORECASE)
    if m_either:
        parts = _split_top_level(m_either.group(1), ("or",))
        if len(parts) > 1:
            return {"any": [_parse_condition(p, literals) for p in parts]}

    # Leaf condition
    return _parse_leaf(s, literals)


# ---------------------------------------------------------------------------
# Leaf fact + operator + value parser
# ---------------------------------------------------------------------------

def _match_fact_keyword(clause_lower: str) -> str | None:
    """Match a natural-English clause to its exact Keyword Table fact/feature."""
    # Direct keyword if ever present
    for kw in sorted(ALL_KNOWN_FACTS, key=len, reverse=True):
        if kw in clause_lower:
            return kw

    # Built-in facts
    if "available balance" in clause_lower or "could still spend" in clause_lower or "account balance" in clause_lower:
        return "account.balance"
    if ("dhaka" in clause_lower or "clock" in clause_lower or "hour of the" in clause_lower) and "hour" in clause_lower:
        return "txn.hour"
    if any(w in clause_lower for w in ("usual city", "home city", "home_geo", "home location", "usual district", "home district")):
        return "txn.geo_is_home"
    if ("percent" in clause_lower and "monthly" in clause_lower) or "monthly average" in clause_lower:
        return "txn.amount_pct_of_monthly_avg"
    if ("sum" in clause_lower or "total" in clause_lower) and ("new payee" in clause_lower or "never paid before" in clause_lower):
        return "f.out_new_sum_90m"
    if "never paid before" in clause_lower or "payee is new" in clause_lower or "new payee" in clause_lower:
        return "counterparty.is_new"
    if "days ago" in clause_lower and "first paid" in clause_lower:
        return "counterparty.first_seen_days"
    if "confirmed" in clause_lower and "fraud" in clause_lower:
        return "counterparty.confirmed_fraud"
    if "added" in clause_lower and "beneficiary" in clause_lower and "minute" in clause_lower:
        return "counterparty.mins_since_beneficiary_add"

    # Features (f.*)
    if "sim" in clause_lower and ("swap" in clause_lower or "swapped" in clause_lower) and "minute" in clause_lower:
        return "f.mins_since_sim_swap"
    if "device change" in clause_lower and "minute" in clause_lower:
        return "f.mins_since_device_change"
    if "password reset" in clause_lower and "minute" in clause_lower:
        return "f.mins_since_reset"
    if "failed" in clause_lower and "log in" in clause_lower or "failed login" in clause_lower:
        m_win = re.search(r"(\d+)\s+minutes?", clause_lower)
        if m_win:
            w = int(m_win.group(1))
            if "same device" in clause_lower or "this device" in clause_lower:
                if w == 30:
                    return "f.dev_fail_30m"
            if w == 25:
                return "f.failed_25m"
            if w in (20, 30, 45, 60):
                return f"f.failed_logins_{w}m"
        if "minute" in clause_lower and ("since" in clause_lower or "ago" in clause_lower):
            return "f.mins_since_fail"
    if ("successful login" in clause_lower or "logged in" in clause_lower) and "minute" in clause_lower:
        return "f.mins_since_login"

    # Outgoing payments
    if "outgoing payment" in clause_lower or "transfers, mfs cash-outs, card payments or bill payments" in clause_lower:
        m_win = re.search(r"(\d+)\s+minutes?", clause_lower)
        if "sum" in clause_lower or "total" in clause_lower:
            if m_win:
                w = int(m_win.group(1))
                if "including this" in clause_lower or "including the current" in clause_lower:
                    return "f.out_sum_30m_inc"
                if w in (15, 30, 60, 90):
                    return f"f.out_sum_{w}m"
        if m_win:
            w = int(m_win.group(1))
            if w == 60:
                return "f.out_cnt_60m"
            if w in (10, 15, 20, 25, 30):
                return f"f.out_count_{w}m"
        if "minute" in clause_lower:
            return "f.mins_since_out"

    if "mfs" in clause_lower or "cash-out" in clause_lower or "cash out" in clause_lower:
        if "agent" in clause_lower:
            return "f.agents_90m"
        if "largest" in clause_lower or "max" in clause_lower:
            return "f.cash_max_45m"
        if "same customer" in clause_lower or "this customer" in clause_lower:
            return "f.cash_count_60m"
        return "f.cashouts_10m"

    if "card payment" in clause_lower or "card transaction" in clause_lower:
        if "100" in clause_lower or "small" in clause_lower:
            return "f.small_card_10m"
        if "largest" in clause_lower or "max" in clause_lower:
            if "120" in clause_lower:
                return "f.card_max_120m"
            return "f.card_max_30m"
        m_win = re.search(r"(\d+)\s+minutes?", clause_lower)
        if m_win:
            w = int(m_win.group(1))
            return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(w)

    if "bill payment" in clause_lower:
        return "f.bills_20m"

    if "different" in clause_lower and "account" in clause_lower and "payee" in clause_lower:
        m_win = re.search(r"(\d+)\s+minutes?", clause_lower)
        if m_win:
            w = int(m_win.group(1))
            if w == 15:
                return "f.senders_15m"
            if w == 30:
                return "f.cp_senders_30m"
            if w == 60:
                return "f.senders_to_cp_60m" if "including" in clause_lower else "f.payers_60m"

    if "different" in clause_lower and "customer" in clause_lower and "device" in clause_lower:
        return "f.dev_people_60m"
    if "different" in clause_lower and "device" in clause_lower and "customer" in clause_lower:
        return "f.devices_60m"
    if "10000" in clause_lower and "device" in clause_lower:
        return "f.dev_big_60m"
    if "latest" in clause_lower and "memo" in clause_lower:
        return "f.last_out_memo" if ("cash-out" in clause_lower or "outgoing" in clause_lower) else "f.last_memo"
    if "latest" in clause_lower and "reset" in clause_lower and "method" in clause_lower:
        return "f.last_reset_method"
    if "new device" in clause_lower and "latest" in clause_lower:
        return "f.new_device"
    if "largest" in clause_lower and "transfer" in clause_lower:
        return "f.tr_max_60m"
    if "new payee" in clause_lower and ("sum" in clause_lower or "total" in clause_lower):
        return "f.out_new_sum_90m"
    if ("sum" in clause_lower or "total" in clause_lower) and "customer" in clause_lower and "60" in clause_lower:
        return "f.cust_amt_60m"

    # Event fields
    if "amount" in clause_lower:
        return "event.amount"
    if "rail" in clause_lower or "sent by" in clause_lower:
        return "event.rail"
    if "memo" in clause_lower:
        return "event.memo"
    if "segment" in clause_lower or "elderly" in clause_lower:
        return "event.customer.segment"
    if "age band" in clause_lower or "aged " in clause_lower:
        return "event.customer.age_band"
    if "account age" in clause_lower or "account was opened" in clause_lower:
        return "event.customer.account_age_days"
    if "last active" in clause_lower or "inactive" in clause_lower:
        return "event.customer.last_active_days"
    if "average monthly" in clause_lower:
        return "event.customer.avg_monthly_out"
    if "merchant" in clause_lower and "category" in clause_lower:
        return "event.merchant.category"
    if "merchant" in clause_lower and "country" in clause_lower:
        return "event.merchant.country"
    if "biller" in clause_lower:
        return "event.biller_category"
    if "entry mode" in clause_lower or "online" in clause_lower or "pos" in clause_lower:
        return "event.entry_mode"
    if "source country" in clause_lower or "remittance came from" in clause_lower:
        return "event.source_country"
    if "reset" in clause_lower and "method" in clause_lower:
        return "event.method"
    if "event type" in clause_lower:
        return "event.type"
    if "geo" in clause_lower or "city" in clause_lower:
        return "event.geo"
    if "device" in clause_lower:
        return "event.device_id"
    if "payee" in clause_lower and "bank" in clause_lower:
        return "event.counterparty.bank"
    if "payee" in clause_lower and "name" in clause_lower:
        return "event.counterparty.name"
    if "payee" in clause_lower and "account" in clause_lower:
        return "event.counterparty.account_id"

    return None


def _parse_leaf(clause: str, literals: list[str]) -> dict[str, Any]:
    s = clause.strip()
    sl = s.lower()

    fact = _match_fact_keyword(sl)
    if fact is None:
        # Unknown fact from §1.4/§1.6 item 5: "Anything the keyword table does not define counts as missing."
        fact = "__unknown__"

    # Special shorthands
    if (
        fact == "counterparty.is_new"
        and ("never paid before" in sl or "payee is new" in sl)
        and not re.search(r"\b(?:equals|is\s+equal\s+to|is\s+true|is\s+false|not)\b", sl)
    ):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if fact == "event.customer.age_band" and "aged 60 or more" in sl:
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    if fact == "event.customer.segment" and "elderly" in sl and "not" not in sl and "one of" not in sl and "none of" not in sl:
        return {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}

    # is_missing
    if "is missing or null" in sl or "is missing" in sl:
        return {"fact": fact, "op": "is_missing", "value": None}

    # contains_any
    m_ca = re.search(r"contains\s+any\s+of\s+these,\s*ignoring\s+case:\s*(.+)$", s, flags=re.IGNORECASE)
    if m_ca:
        items = [_unmask_value(x, literals) for x in m_ca.group(1).split(",") if x.strip()]
        return {"fact": fact, "op": "contains_any", "value": items}

    # in / not_in
    if "empty list of values" in sl:
        op = "not_in" if "none of" in sl else "in"
        return {"fact": fact, "op": op, "value": []}

    m_in = re.search(r"is\s+(one|none)\s+of(?:\s+these)?\s*:?\s*(.+)$", s, flags=re.IGNORECASE)
    if m_in:
        op = "in" if m_in.group(1).lower() == "one" else "not_in"
        raw_items = re.split(r"\s*,\s*|\s+or\s+", m_in.group(2))
        items = [_unmask_value(x, literals) for x in raw_items if x.strip()]
        return {"fact": fact, "op": op, "value": items}

    # "minutes ago or less" -> lte
    m_ago_lte = re.search(r"(-?\d+)\s+minutes?\s+ago\s+or\s+less", sl)
    if m_ago_lte:
        return {"fact": fact, "op": "lte", "value": int(m_ago_lte.group(1))}

    # "minutes ago or more" -> gte
    m_ago_gte = re.search(r"(-?\d+)\s+minutes?\s+ago\s+or\s+more", sl)
    if m_ago_gte:
        return {"fact": fact, "op": "gte", "value": int(m_ago_gte.group(1))}

    # Numeric boundaries
    m_gte = re.search(r"(?:at\s+least\s+(-?\d+)|(-?\d+)\s+(?:\w+\s+)?or\s+more)", sl)
    if m_gte:
        num = int(m_gte.group(1) or m_gte.group(2))
        return {"fact": fact, "op": "gte", "value": num}

    m_lte = re.search(r"(?:no\s+more\s+than\s+(-?\d+)|at\s+most\s+(-?\d+)|(-?\d+)\s+(?:\w+\s+)?or\s+less)", sl)
    if m_lte:
        num = int(m_lte.group(1) or m_lte.group(2) or m_lte.group(3))
        return {"fact": fact, "op": "lte", "value": num}

    m_gt = re.search(r"more\s+than\s+(-?\d+)", sl)
    if m_gt:
        return {"fact": fact, "op": "gt", "value": int(m_gt.group(1))}

    m_lt = re.search(r"less\s+than\s+(-?\d+)", sl)
    if m_lt:
        return {"fact": fact, "op": "lt", "value": int(m_lt.group(1))}

    # neq
    m_neq = re.search(r"(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)$", s, flags=re.IGNORECASE)
    if m_neq:
        return {"fact": fact, "op": "neq", "value": _unmask_value(m_neq.group(1), literals)}

    # eq (prefer explicit 'equals' / 'is equal to' before bare 'is')
    m_eq = re.search(r"(?:equals|is\s+equal\s+to)\s+(.+)$", s, flags=re.IGNORECASE)
    if not m_eq:
        m_eq = re.search(r".*\b(?:sent\s+by|is)\b\s+(.+)$", s, flags=re.IGNORECASE)
    if m_eq:
        return {"fact": fact, "op": "eq", "value": _unmask_value(m_eq.group(1), literals)}

    raise CompilationError(f"Cannot parse leaf condition: {clause}")


def compile_rule(rule_dict: dict[str, Any]) -> CompiledRule:
    rule_id = rule_dict["id"]
    priority = rule_dict["priority"]
    enabled = rule_dict["enabled"]
    text = rule_dict["text"]

    cond_text, outcome, stop = _extract_outcome_and_condition(text)
    masked, literals = _mask_quotes(cond_text)
    when = _parse_condition(masked, literals)

    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then=outcome,
        stop=stop,
    )


def compile_ruleset(ruleset_dict: dict[str, Any]) -> CompiledRuleset:
    version = ruleset_dict["version"]
    default_obj = ruleset_dict["default"]
    default_decision = default_obj["decision"]
    default_reason = default_obj["reason"]
    compiled_rules = [compile_rule(r) for r in ruleset_dict.get("rules", [])]
    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=compiled_rules,
    )
