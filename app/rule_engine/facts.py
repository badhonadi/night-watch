from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.models import DHAKA_TZ, MONEY_OUT_TYPES
from app.rule_engine.keywords import EVENT_FIELD_KEYWORDS, FEATURE_KEYWORDS

_OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def _get_path(event: dict[str, Any], path: str) -> Any:
    """Resolve dotted path inside an event dict, returning None if absent or null."""
    cur: Any = event
    for part in path.split("."):
        if type(cur) is not dict or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


def _in_window(cur_ts: datetime, past_ts: datetime, minutes: int) -> bool:
    diff = (cur_ts - past_ts).total_seconds()
    return 0 <= diff <= minutes * 60


def _mins_since(cur_ts: datetime, past_ts: datetime) -> int:
    return int((cur_ts - past_ts).total_seconds() // 60)


class FactResolver:
    """Computes and caches event fields, built-in facts, and features for a single event."""

    def __init__(
        self,
        event: dict[str, Any],
        event_ts: datetime,
        available_balance_before: int | None,
        confirmed_fraud_payees: set[str],
        history: list[tuple[int, datetime, dict[str, Any]]],
    ) -> None:
        self.event = event
        self.ts = event_ts
        self.ts_dhaka = event_ts.astimezone(DHAKA_TZ)
        self.ev_type = event.get("type")
        self.available_balance_before = available_balance_before
        self.confirmed_fraud_payees = confirmed_fraud_payees
        self.history = history
        self._cache: dict[str, Any] = {}

    def get(self, keyword: str) -> Any:
        if keyword in self._cache:
            return self._cache[keyword]
        val = self._compute(keyword)
        self._cache[keyword] = val
        return val

    def _compute(self, keyword: str) -> Any:
        if keyword in EVENT_FIELD_KEYWORDS:
            return _get_path(self.event, keyword[len("event.") :])

        # Built-in facts
        if keyword == "account.balance":
            if self.ev_type in MONEY_OUT_TYPES:
                return self.available_balance_before
            return None

        if keyword == "txn.hour":
            if self.ev_type in MONEY_OUT_TYPES:
                return self.ts_dhaka.hour
            return None

        if keyword == "txn.geo_is_home":
            if self.ev_type in MONEY_OUT_TYPES:
                geo = self.event.get("geo")
                home_geo = _get_path(self.event, "customer.home_geo")
                if geo is not None and home_geo is not None:
                    return geo == home_geo
            return None

        if keyword == "txn.amount_pct_of_monthly_avg":
            if self.ev_type in MONEY_OUT_TYPES:
                amount = self.event.get("amount")
                avg = _get_path(self.event, "customer.avg_monthly_out")
                if type(amount) is int and type(avg) is int:
                    return (amount * 100) // max(1, avg)
            return None

        if keyword == "counterparty.is_new":
            if self.ev_type == "TRANSFER":
                cp = self.event.get("counterparty")
                if type(cp) is dict and "first_seen" in cp:
                    return cp["first_seen"] is None
            return None

        if keyword == "counterparty.first_seen_days":
            if self.ev_type == "TRANSFER":
                fs = _get_path(self.event, "counterparty.first_seen")
                if type(fs) is str:
                    fs_date = date.fromisoformat(fs)
                    return (self.ts_dhaka.date() - fs_date).days
            return None

        if keyword == "counterparty.confirmed_fraud":
            if self.ev_type == "TRANSFER":
                cp_acc = _get_path(self.event, "counterparty.account_id")
                if cp_acc is not None:
                    return cp_acc in self.confirmed_fraud_payees
            return None

        if keyword == "counterparty.mins_since_beneficiary_add":
            if self.ev_type == "TRANSFER":
                cust_id = _get_path(self.event, "customer.id")
                cp_acc = _get_path(self.event, "counterparty.account_id")
                if cust_id is None or cp_acc is None:
                    return None
                for _, past_ts, past_ev in reversed(self.history):
                    if past_ev.get("type") == "BENEFICIARY_ADD":
                        if (
                            _get_path(past_ev, "customer.id") == cust_id
                            and _get_path(past_ev, "beneficiary.account_id") == cp_acc
                        ):
                            return _mins_since(self.ts, past_ts)
                return None
            return None

        if keyword in FEATURE_KEYWORDS:
            return self._compute_feature(keyword)

        # Unknown keyword -> missing
        return None

    def _compute_feature(self, kw: str) -> Any:
        # 1. Count distinct values
        if kw == "f.agents_90m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            seen: set[tuple[type, Any]] = set()
            for _, past_ts, past_ev in self.history:
                if (
                    past_ev.get("type") == "MFS_CASHOUT"
                    and past_ev.get("account_id") == acc
                    and _in_window(self.ts, past_ts, 90)
                ):
                    ag = past_ev.get("agent_id")
                    if ag is not None:
                        seen.add((type(ag), ag))
            if self.ev_type == "MFS_CASHOUT":
                ag = self.event.get("agent_id")
                if ag is not None:
                    seen.add((type(ag), ag))
            return len(seen)

        if kw in ("f.cp_senders_30m", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m"):
            cp_acc = _get_path(self.event, "counterparty.account_id")
            if cp_acc is None:
                return None
            window, include_cur = {
                "f.cp_senders_30m": (30, True),
                "f.payers_60m": (60, False),
                "f.senders_15m": (15, True),
                "f.senders_to_cp_60m": (60, True),
            }[kw]
            seen_acc: set[tuple[type, Any]] = set()
            for _, past_ts, past_ev in self.history:
                if (
                    past_ev.get("type") == "TRANSFER"
                    and _get_path(past_ev, "counterparty.account_id") == cp_acc
                    and _in_window(self.ts, past_ts, window)
                ):
                    a = past_ev.get("account_id")
                    if a is not None:
                        seen_acc.add((type(a), a))
            if include_cur and self.ev_type == "TRANSFER":
                a = self.event.get("account_id")
                if a is not None:
                    seen_acc.add((type(a), a))
            return len(seen_acc)

        if kw == "f.dev_people_60m":
            dev = self.event.get("device_id")
            if dev is None:
                return None
            seen_cust: set[tuple[type, Any]] = set()
            for _, past_ts, past_ev in self.history:
                if (
                    past_ev.get("type") in ("LOGIN", "TRANSFER")
                    and past_ev.get("device_id") == dev
                    and _in_window(self.ts, past_ts, 60)
                ):
                    cid = _get_path(past_ev, "customer.id")
                    if cid is not None:
                        seen_cust.add((type(cid), cid))
            return len(seen_cust)

        if kw == "f.devices_60m":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            seen_dev: set[tuple[type, Any]] = set()
            for _, past_ts, past_ev in self.history:
                if (
                    past_ev.get("type") == "LOGIN"
                    and _get_path(past_ev, "customer.id") == cid
                    and _in_window(self.ts, past_ts, 60)
                ):
                    d = past_ev.get("device_id")
                    if d is not None:
                        seen_dev.add((type(d), d))
            return len(seen_dev)

        # 2. Counts
        if kw == "f.bills_20m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "BILL_PAY"
                and pev.get("account_id") == acc
                and _in_window(self.ts, pts, 20)
            )

        if kw in ("f.card_30m", "f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m"):
            card = self.event.get("card_id")
            if card is None:
                return None
            window = {
                "f.card_30m": 30,
                "f.card_cnt_5m": 5,
                "f.card_count_10m": 10,
                "f.card_txn_15m": 15,
            }[kw]
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "CARD_TXN"
                and pev.get("card_id") == card
                and _in_window(self.ts, pts, window)
            )

        if kw == "f.small_card_10m":
            card = self.event.get("card_id")
            if card is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "CARD_TXN"
                and pev.get("card_id") == card
                and type(pev.get("amount")) is int
                and pev["amount"] <= 100
                and _in_window(self.ts, pts, 10)
            )

        if kw == "f.cash_count_60m":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "MFS_CASHOUT"
                and _get_path(pev, "customer.id") == cid
                and _in_window(self.ts, pts, 60)
            )

        if kw == "f.cashouts_10m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "MFS_CASHOUT"
                and pev.get("account_id") == acc
                and _in_window(self.ts, pts, 10)
            )

        if kw == "f.dev_big_60m":
            dev = self.event.get("device_id")
            if dev is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") in ("TRANSFER", "MFS_CASHOUT")
                and pev.get("device_id") == dev
                and type(pev.get("amount")) is int
                and pev["amount"] >= 10000
                and _in_window(self.ts, pts, 60)
            )

        if kw == "f.dev_fail_30m":
            dev = self.event.get("device_id")
            if dev is None:
                return None
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "LOGIN"
                and pev.get("device_id") == dev
                and pev.get("success") is False
                and _in_window(self.ts, pts, 30)
            )

        if kw in (
            "f.failed_25m",
            "f.failed_logins_20m",
            "f.failed_logins_30m",
            "f.failed_logins_45m",
            "f.failed_logins_60m",
        ):
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            window = {
                "f.failed_25m": 25,
                "f.failed_logins_20m": 20,
                "f.failed_logins_30m": 30,
                "f.failed_logins_45m": 45,
                "f.failed_logins_60m": 60,
            }[kw]
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") == "LOGIN"
                and _get_path(pev, "customer.id") == cid
                and pev.get("success") is False
                and _in_window(self.ts, pts, window)
            )

        if kw in (
            "f.out_cnt_60m",
            "f.out_count_10m",
            "f.out_count_15m",
            "f.out_count_20m",
            "f.out_count_25m",
            "f.out_count_30m",
        ):
            acc = self.event.get("account_id")
            if acc is None:
                return None
            window = {
                "f.out_cnt_60m": 60,
                "f.out_count_10m": 10,
                "f.out_count_15m": 15,
                "f.out_count_20m": 20,
                "f.out_count_25m": 25,
                "f.out_count_30m": 30,
            }[kw]
            return sum(
                1
                for _, pts, pev in self.history
                if pev.get("type") in _OUTGOING_TYPES
                and pev.get("account_id") == acc
                and _in_window(self.ts, pts, window)
            )

        # 3. Sums
        if kw == "f.cust_amt_60m":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            total = 0
            for _, pts, pev in self.history:
                if (
                    pev.get("type") in ("TRANSFER", "LOGIN")
                    and _get_path(pev, "customer.id") == cid
                    and _in_window(self.ts, pts, 60)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int:
                        total += amt
            return total

        if kw == "f.out_new_sum_90m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            total = 0
            for _, pts, pev in self.history:
                if (
                    pev.get("type") == "TRANSFER"
                    and pev.get("account_id") == acc
                    and _get_path(pev, "counterparty.first_seen") is None
                    and _in_window(self.ts, pts, 90)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int:
                        total += amt
            return total

        if kw in (
            "f.out_sum_30m_inc",
            "f.out_sum_15m",
            "f.out_sum_30m",
            "f.out_sum_60m",
            "f.out_sum_90m",
        ):
            acc = self.event.get("account_id")
            if acc is None:
                return None
            window, include_cur = {
                "f.out_sum_30m_inc": (30, True),
                "f.out_sum_15m": (15, False),
                "f.out_sum_30m": (30, False),
                "f.out_sum_60m": (60, False),
                "f.out_sum_90m": (90, False),
            }[kw]
            total = 0
            for _, pts, pev in self.history:
                if (
                    pev.get("type") in _OUTGOING_TYPES
                    and pev.get("account_id") == acc
                    and _in_window(self.ts, pts, window)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int:
                        total += amt
            if include_cur and self.ev_type in _OUTGOING_TYPES:
                amt = self.event.get("amount")
                if type(amt) is int:
                    total += amt
            return total

        # 4. Maxes
        if kw in ("f.card_max_120m", "f.card_max_30m"):
            card = self.event.get("card_id")
            if card is None:
                return None
            window, include_cur = (120, True) if kw == "f.card_max_120m" else (30, False)
            best: int | None = None
            for _, pts, pev in self.history:
                if (
                    pev.get("type") == "CARD_TXN"
                    and pev.get("card_id") == card
                    and _in_window(self.ts, pts, window)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int and (best is None or amt > best):
                        best = amt
            if include_cur and self.ev_type == "CARD_TXN":
                amt = self.event.get("amount")
                if type(amt) is int and (best is None or amt > best):
                    best = amt
            return best

        if kw == "f.cash_max_45m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            best = None
            for _, pts, pev in self.history:
                if (
                    pev.get("type") == "MFS_CASHOUT"
                    and pev.get("account_id") == acc
                    and _in_window(self.ts, pts, 45)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int and (best is None or amt > best):
                        best = amt
            return best

        if kw == "f.tr_max_60m":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            best = None
            for _, pts, pev in self.history:
                if (
                    pev.get("type") == "TRANSFER"
                    and pev.get("account_id") == acc
                    and _in_window(self.ts, pts, 60)
                ):
                    amt = pev.get("amount")
                    if type(amt) is int and (best is None or amt > best):
                        best = amt
            return best

        # 5. Latest field values
        if kw == "f.last_memo":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            for _, _, pev in reversed(self.history):
                if pev.get("type") == "TRANSFER" and pev.get("account_id") == acc:
                    return pev.get("memo")
            return None

        if kw == "f.last_out_memo":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            for _, _, pev in reversed(self.history):
                if pev.get("type") in ("TRANSFER", "MFS_CASHOUT") and pev.get("account_id") == acc:
                    return pev.get("memo")
            return None

        if kw == "f.last_reset_method":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, _, pev in reversed(self.history):
                if pev.get("type") == "PASSWORD_RESET" and _get_path(pev, "customer.id") == cid:
                    return pev.get("method")
            return None

        if kw == "f.new_device":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, _, pev in reversed(self.history):
                if pev.get("type") == "DEVICE_CHANGE" and _get_path(pev, "customer.id") == cid:
                    return pev.get("new_device_id")
            return None

        # 6. Minutes since
        if kw == "f.mins_since_device_change":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, pts, pev in reversed(self.history):
                if pev.get("type") == "DEVICE_CHANGE" and _get_path(pev, "customer.id") == cid:
                    return _mins_since(self.ts, pts)
            return None

        if kw == "f.mins_since_fail":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, pts, pev in reversed(self.history):
                if (
                    pev.get("type") == "LOGIN"
                    and _get_path(pev, "customer.id") == cid
                    and pev.get("success") is False
                ):
                    return _mins_since(self.ts, pts)
            return None

        if kw == "f.mins_since_login":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, pts, pev in reversed(self.history):
                if (
                    pev.get("type") == "LOGIN"
                    and _get_path(pev, "customer.id") == cid
                    and pev.get("success") is True
                ):
                    return _mins_since(self.ts, pts)
            return None

        if kw == "f.mins_since_out":
            acc = self.event.get("account_id")
            if acc is None:
                return None
            for _, pts, pev in reversed(self.history):
                if pev.get("type") in _OUTGOING_TYPES and pev.get("account_id") == acc:
                    return _mins_since(self.ts, pts)
            return None

        if kw == "f.mins_since_reset":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, pts, pev in reversed(self.history):
                if pev.get("type") == "PASSWORD_RESET" and _get_path(pev, "customer.id") == cid:
                    return _mins_since(self.ts, pts)
            return None

        if kw == "f.mins_since_sim_swap":
            cid = _get_path(self.event, "customer.id")
            if cid is None:
                return None
            for _, pts, pev in reversed(self.history):
                if pev.get("type") == "SIM_SWAP" and _get_path(pev, "customer.id") == cid:
                    return _mins_since(self.ts, pts)
            return None

        return None
