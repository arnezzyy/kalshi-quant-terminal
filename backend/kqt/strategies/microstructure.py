"""Strategy D — order-book microstructure: is an apparently attractive trade realistically executable?

Returns a constraint (not a probability): spread, top-of-book depth, imbalance, quote-revision intensity,
trade intensity, recent taker-flow direction (adverse-selection proxy) and estimated slippage for a size.
"""
from __future__ import annotations

import time
from collections import deque
from decimal import Decimal

from ..marketdata.orderbook import OrderBook
from .base import StrategyOutput

VERSION = "D-1.0"


class FlowTracker:
    """Per-ticker rolling activity counters fed by WS deltas and trades."""

    def __init__(self, horizon_s: float = 300.0):
        self.horizon = horizon_s
        self.deltas: dict[str, deque] = {}
        self.trades: dict[str, deque] = {}   # (ts, yes_price, count, taker_side)

    def on_delta(self, ticker: str, ts: float | None = None):
        ts = time.time() if ts is None else ts
        dq = self.deltas.setdefault(ticker, deque(maxlen=5000))
        dq.append(ts)
        while dq and dq[0] < ts - self.horizon:          # only the trailing horizon is ever read (stats())
            dq.popleft()

    def on_trade(self, ticker: str, yes_price: float, count: float, taker_side: str | None, ts: float | None = None):
        ts = time.time() if ts is None else ts
        dq = self.trades.setdefault(ticker, deque(maxlen=2000))
        dq.append((ts, yes_price, count, taker_side))
        while dq and dq[0][0] < ts - self.horizon:
            dq.popleft()

    def _recent(self, dq: deque | None, now: float):
        if not dq:
            return []
        return [x for x in dq if (x if isinstance(x, float) else x[0]) >= now - self.horizon]

    def stats(self, ticker: str, now: float | None = None) -> dict:
        now = now or time.time()
        d = self._recent(self.deltas.get(ticker), now)
        tr = self._recent(self.trades.get(ticker), now)
        vol = sum(t[2] for t in tr)
        yes_flow = sum(t[2] for t in tr if t[3] == "yes")
        no_flow = sum(t[2] for t in tr if t[3] == "no")
        last_trade = tr[-1][1] if tr else None
        return {
            "quote_revisions_per_min": len(d) / (self.horizon / 60),
            "trades_5m": len(tr), "volume_5m": vol,
            "taker_flow_yes_minus_no": (yes_flow - no_flow) / vol if vol else 0.0,
            "last_trade_yes_price": last_trade,
        }


def evaluate(book: OrderBook, flow: FlowTracker, side: str, qty: Decimal, max_spread: Decimal,
             min_depth: Decimal, max_book_age_s: float) -> StrategyOutput:
    now = time.time()
    spread = book.spread()
    asks = book.asks(side)
    top_depth = asks[0].size if asks else Decimal(0)
    est = book.walk(side, qty)
    age = book.age_s()
    st = flow.stats(book.ticker, now)
    reasons = []
    if not book.synced:
        reasons.append("book not synced")
    if age is None or age > max_book_age_s:
        reasons.append(f"book stale ({age if age is None else round(age, 1)}s)")
    if spread is None:
        reasons.append("one-sided or empty book")
    elif spread > max_spread:
        reasons.append(f"spread {spread} > max {max_spread}")
    if top_depth < min_depth and est.filled < min_depth:
        reasons.append(f"depth {est.filled} < min {min_depth}")
    slippage = (est.avg_price - asks[0].price) if (asks and est.filled > 0) else None
    # adverse selection proxy: if recent taker flow strongly opposes our side, flag it
    flow_against = (st["taker_flow_yes_minus_no"] < -0.6 and side == "yes") or \
                   (st["taker_flow_yes_minus_no"] > 0.6 and side == "no")
    executable = not reasons
    features = {
        "spread": None if spread is None else str(spread), "top_depth": str(top_depth),
        "fillable_qty": str(est.filled), "avg_fill_price": str(est.avg_price),
        "slippage_vs_top": None if slippage is None else str(slippage),
        "imbalance_top3": book.imbalance(3), "book_age_s": age,
        "adverse_flow_warning": flow_against, **st,
    }
    return StrategyOutput(
        strategy="D_microstructure", version=VERSION, ticker=book.ticker, prob_yes=None, uncertainty=None,
        data_freshness_s=age, valid_until_ms=int((now + 2) * 1000), features=features,
        constraint={"executable": executable, "reasons": reasons, "max_fillable": str(est.filled)},
        explanation=("Executable" if executable else "Not executable: " + "; ".join(reasons)) +
                    f". Spread={features['spread']}, top depth={top_depth}, walk avg={est.avg_price} for {qty}.",
    )
