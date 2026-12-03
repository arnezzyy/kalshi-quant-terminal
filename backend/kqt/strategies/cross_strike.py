"""Strategy C — cross-strike / relative-value consistency within one expiry.

Checks (all with EXECUTABLE prices, fees and displayed depth):
 1. Monotonicity: for 'greater' markets of one event, P(>K) must be non-increasing in K.
    Executable vertical: buy YES(K1) + buy NO(K2) with K1 < K2 pays ≥ $1 in every state
    (A≤K1: 0+1, K1<A≤K2: 1+1, A>K2: 1+0). Arbitrage if total all-in cost < $1.
 2. Range basket: if 'between'/'less'/'greater' brackets of an event partition the line, buying YES on all
    brackets pays exactly $1. Arbitrage if total all-in cost < $1 (coverage verified first).
Multi-leg fill risk: legs execute separately; Stage 1 reports these as observations and never paper-trades
them automatically.
"""
from __future__ import annotations

import time
from decimal import Decimal

from ..decision.fees import FeeModel
from ..kalshi.models import Market
from ..marketdata.orderbook import OrderBook
from ..util import ONE, ZERO
from .base import StrategyOutput

VERSION = "C-1.0"


def _leg(book: OrderBook, side: str, fees: FeeModel, qty: Decimal = ONE):
    est = book.walk(side, qty)
    if est.filled < qty:
        return None
    cash, fee = fees.fill_cost_levels([(lv.price, lv.size) for lv in est.levels])
    return cash, fee, est


def check_event(markets: list[Market], books: dict[str, OrderBook], fees: FeeModel) -> list[StrategyOutput]:
    out: list[StrategyOutput] = []
    now = time.time()
    greater = sorted([m for m in markets if m.strike_type in ("greater", "greater_or_equal")
                      and m.floor_strike is not None and m.ticker in books and books[m.ticker].synced],
                     key=lambda m: m.floor_strike)
    # 1. monotonicity via mids + executable verticals between adjacent strikes
    violations = []
    for a, b in zip(greater, greater[1:]):
        ba, bb = books[a.ticker], books[b.ticker]
        ma, mb = ba.mid(), bb.mid()
        if ma is not None and mb is not None and mb > ma + Decimal("0.02"):
            violations.append({"low": a.ticker, "high": b.ticker, "mid_low": str(ma), "mid_high": str(mb)})
        y = _leg(ba, "yes", fees)
        n = _leg(bb, "no", fees)
        if y and n:
            total = y[0] + n[0]
            if total < ONE:
                out.append(StrategyOutput(
                    strategy="C_cross_strike", version=VERSION, ticker=f"{a.ticker}+{b.ticker}", prob_yes=None,
                    uncertainty=None, data_freshness_s=max(ba.age_s() or 0, bb.age_s() or 0),
                    valid_until_ms=int((now + 2) * 1000),
                    features={"type": "vertical", "buy_yes": a.ticker, "buy_no": b.ticker,
                              "cost_all_in": str(total), "min_payout": "1", "locked_edge": str(ONE - total),
                              "depth_yes": str(ba.depth("yes")), "depth_no": str(bb.depth("no"))},
                    constraint={"multi_leg": True, "auto_trade": False},
                    explanation=(f"Buy YES {a.ticker} + NO {b.ticker} costs {total} all-in for ≥$1 payout; "
                                 f"locked edge {ONE - total}/pair before leg risk.")))
    if violations:
        out.append(StrategyOutput(
            strategy="C_cross_strike", version=VERSION, ticker=greater[0].event_ticker if greater else None,
            prob_yes=None, uncertainty=None, data_freshness_s=None, valid_until_ms=int((now + 2) * 1000),
            features={"type": "monotonicity", "violations": violations[:20]},
            constraint={"informational": True},
            explanation=f"{len(violations)} adjacent-strike monotonicity violations on mids (>2¢)."))
    # 2. range basket
    brackets = [m for m in markets if m.strike_type in ("between", "less", "less_or_equal", "greater", "greater_or_equal")
                and m.ticker in books and books[m.ticker].synced]
    between = [m for m in brackets if m.strike_type == "between"]
    if between:
        lows = [m for m in brackets if m.strike_type in ("less", "less_or_equal")]
        highs = [m for m in brackets if m.strike_type in ("greater", "greater_or_equal")]
        if _partition_ok(between, lows, highs):
            legs = sorted(between, key=lambda m: m.floor_strike) + lows + highs
            total, ok = ZERO, True
            for m in legs:
                r = _leg(books[m.ticker], "yes", fees)
                if not r:
                    ok = False
                    break
                total += r[0]
            if ok:
                out.append(StrategyOutput(
                    strategy="C_cross_strike", version=VERSION, ticker=legs[0].event_ticker, prob_yes=None,
                    uncertainty=None, data_freshness_s=None, valid_until_ms=int((now + 2) * 1000),
                    features={"type": "range_basket", "legs": len(legs), "cost_all_in": str(total),
                              "payout": "1", "locked_edge": str(ONE - total)},
                    constraint={"multi_leg": True, "auto_trade": False, "arbitrage": total < ONE},
                    explanation=f"Buying YES on all {len(legs)} brackets costs {total} all-in for exactly $1."))
    return out


def _partition_ok(between: list[Market], lows: list[Market], highs: list[Market]) -> bool:
    """Brackets must be contiguous with one tail on each side (allowing a 0.01 boundary convention gap)."""
    if len(lows) != 1 or len(highs) != 1:
        return False
    b = sorted(between, key=lambda m: m.floor_strike)
    tol = Decimal("0.0101")
    for x, y in zip(b, b[1:]):
        if y.floor_strike - x.cap_strike > tol:
            return False
    if b[0].floor_strike - lows[0].cap_strike > tol:
        return False
    if highs[0].floor_strike - b[-1].cap_strike > tol:
        return False
    return True
