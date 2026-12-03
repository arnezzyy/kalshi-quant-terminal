"""Typed views of Kalshi objects. Prices/quantities are Decimal parsed from the *_dollars / *_fp strings."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from ..config import BENCHMARK_RULE_MARKERS, Asset
from ..util import D, parse_ts


@dataclass(frozen=True)
class SettlementRule:
    """Parsed from rules_primary. `verified` is False when the text does not match the expected pattern;
    unverified markets are tracked and displayed but never generate tradeable signals."""
    asset: Asset | None
    benchmark_index: str | None
    averaging_seconds: int | None  # e.g. 60 for "simple average of the sixty seconds"
    verified: bool
    reason: str


_AVG_RE = re.compile(r"simple average of the (sixty|60) seconds", re.I)


def parse_settlement_rule(rules_primary: str, expected_asset: Asset) -> SettlementRule:
    text = rules_primary or ""
    markers = BENCHMARK_RULE_MARKERS[expected_asset]
    has_marker = any(m.lower() in text.lower() for m in markers)
    has_cfb = "CF Benchmarks" in text
    m = _AVG_RE.search(text)
    if not text:
        return SettlementRule(None, None, None, False, "rules_primary missing")
    if not (has_cfb and has_marker):
        return SettlementRule(None, None, None, False, f"rules do not reference expected {expected_asset.value} CF index")
    if not m:
        return SettlementRule(expected_asset, None, None, False, "settlement averaging clause not recognised")
    from ..config import BENCHMARK_INDEX
    return SettlementRule(expected_asset, BENCHMARK_INDEX[expected_asset], 60, True,
                          "60s simple average of CF Benchmarks RTI before close")


@dataclass
class Market:
    ticker: str
    event_ticker: str
    series_ticker: str
    asset: Asset
    status: str
    strike_type: str  # greater | greater_or_equal | less | less_or_equal | between | ...
    floor_strike: Decimal | None
    cap_strike: Decimal | None
    open_time: datetime | None
    close_time: datetime | None
    yes_bid: Decimal
    yes_ask: Decimal
    no_bid: Decimal
    no_ask: Decimal
    last_price: Decimal
    volume: Decimal
    open_interest: Decimal
    rules_primary: str
    rule: SettlementRule
    result: str = ""
    expiration_value: str | None = None
    price_ranges: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def close_ts(self) -> float | None:
        return self.close_time.timestamp() if self.close_time else None

    def payoff_yes(self, settle_value: float) -> bool:
        """YES outcome for a given settlement-average value, per strike_type."""
        lo = float(self.floor_strike) if self.floor_strike is not None else None
        hi = float(self.cap_strike) if self.cap_strike is not None else None
        st = self.strike_type
        if st == "greater":
            return settle_value > lo
        if st == "greater_or_equal":
            return settle_value >= lo
        if st == "less":
            return settle_value < hi
        if st == "less_or_equal":
            return settle_value <= hi
        if st == "between":
            return lo <= settle_value <= hi
        raise ValueError(f"unsupported strike_type {st}")

    @property
    def supported_strike(self) -> bool:
        if self.strike_type in ("greater", "greater_or_equal"):
            return self.floor_strike is not None
        if self.strike_type in ("less", "less_or_equal"):
            return self.cap_strike is not None
        if self.strike_type == "between":
            return self.floor_strike is not None and self.cap_strike is not None
        return False

    def to_public(self) -> dict:
        return {
            "ticker": self.ticker, "event_ticker": self.event_ticker, "series_ticker": self.series_ticker,
            "asset": self.asset.value, "status": self.status, "strike_type": self.strike_type,
            "floor_strike": _s(self.floor_strike), "cap_strike": _s(self.cap_strike),
            "open_time": self.open_time.isoformat() if self.open_time else None,
            "close_time": self.close_time.isoformat() if self.close_time else None,
            "yes_bid": str(self.yes_bid), "yes_ask": str(self.yes_ask),
            "no_bid": str(self.no_bid), "no_ask": str(self.no_ask),
            "last_price": str(self.last_price), "volume": str(self.volume),
            "open_interest": str(self.open_interest), "result": self.result,
            "rule_verified": self.rule.verified, "rule_reason": self.rule.reason,
            "benchmark_index": self.rule.benchmark_index, "rules_primary": self.rules_primary,
        }


def _s(x):
    return None if x is None else str(x)


def _opt_d(x) -> Decimal | None:
    return None if x is None else D(x)


def market_from_api(m: dict, asset: Asset, series_ticker: str) -> Market:
    rules = m.get("rules_primary", "") or ""
    return Market(
        ticker=m["ticker"],
        event_ticker=m.get("event_ticker", ""),
        series_ticker=series_ticker,
        asset=asset,
        status=m.get("status", ""),
        strike_type=m.get("strike_type", "") or "",
        floor_strike=_opt_d(m.get("floor_strike")),
        cap_strike=_opt_d(m.get("cap_strike")),
        open_time=parse_ts(m.get("open_time")),
        close_time=parse_ts(m.get("close_time")),
        yes_bid=D(m.get("yes_bid_dollars")),
        yes_ask=D(m.get("yes_ask_dollars")),
        no_bid=D(m.get("no_bid_dollars")),
        no_ask=D(m.get("no_ask_dollars")),
        last_price=D(m.get("last_price_dollars")),
        volume=D(m.get("volume_fp")),
        open_interest=D(m.get("open_interest_fp")),
        rules_primary=rules,
        rule=parse_settlement_rule(rules, asset),
        result=m.get("result", "") or "",
        expiration_value=m.get("expiration_value"),
        price_ranges=m.get("price_ranges") or [],
        raw=m,
    )
