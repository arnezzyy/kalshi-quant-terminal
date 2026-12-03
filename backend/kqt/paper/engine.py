"""Live-market paper trading (see docs/PAPER_FILLS.md for the fill model).

Fill model (taker, immediate-or-cancel at a limit):
 1. A TRADE decision proposes side, quantity and a limit = worst price level it intends to take.
 2. The order waits `latency_ms` (default 500 ms) to model decision→exchange latency.
 3. The CURRENT observed book is walked at ≤ limit; only displayed depth fills. Partial fills are allowed;
    the remainder is cancelled (IOC). If nothing is available at ≤ limit, the order is rejected.
 4. Fees: quadratic taker model with cent-aligned balance rounding (no rebates).
 5. Queue position, hidden liquidity, resting (maker) orders and our own market impact on later book states
    are NOT modelled. Displayed depth may be consumed by others within the latency window; we use the
    post-latency book, which captures that only partially.
Every record is tagged simulated=True.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable

from ..decision.engine import Decision
from ..decision.fees import FeeModel
from ..kalshi.models import Market
from ..marketdata.orderbook import OrderBook
from ..risk.limits import Exposure, RiskManager
from ..util import ONE, ZERO

log = logging.getLogger("kqt.paper")


@dataclass
class PaperOrder:
    client_order_id: str
    decision_id: str
    ticker: str
    event_ticker: str
    asset: str
    side: str
    qty: Decimal
    limit_price: Decimal
    status: str = "pending"      # pending | filled | partial | rejected | cancelled
    filled_qty: Decimal = ZERO
    avg_price: Decimal | None = None
    fees: Decimal = ZERO
    cash_out: Decimal = ZERO
    reject_reason: str | None = None
    created_ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    updated_ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    simulated: bool = True
    decision_snapshot: dict = field(default_factory=dict)

    def to_row(self) -> dict:
        return {"client_order_id": self.client_order_id, "decision_id": self.decision_id, "ticker": self.ticker,
                "asset": self.asset, "side": self.side, "qty": str(self.qty), "limit_price": str(self.limit_price),
                "status": self.status, "filled_qty": str(self.filled_qty),
                "avg_price": None if self.avg_price is None else str(self.avg_price), "fees": str(self.fees),
                "reject_reason": self.reject_reason, "simulated": True, "created_ts_ms": self.created_ts_ms,
                "updated_ts_ms": self.updated_ts_ms, "data": {**self.decision_snapshot, "event_ticker": self.event_ticker}}

    def to_public(self) -> dict:
        d = self.to_row()
        d["cash_out"] = str(self.cash_out)
        d["event_ticker"] = self.event_ticker
        return d


@dataclass
class PaperPosition:
    ticker: str
    side: str
    asset: str
    event_ticker: str
    close_time: str
    qty: Decimal = ZERO
    cost: Decimal = ZERO          # total cash out incl. fees (= max loss)
    fees: Decimal = ZERO
    status: str = "open"          # open | settled
    payout: Decimal | None = None
    realized_pnl: Decimal | None = None
    opened_ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    closed_ts_ms: int | None = None

    def to_row(self) -> dict:
        return {"ticker": self.ticker, "side": self.side, "asset": self.asset, "event_ticker": self.event_ticker,
                "qty": str(self.qty), "cost": str(self.cost), "fees": str(self.fees), "status": self.status,
                "payout": None if self.payout is None else str(self.payout),
                "realized_pnl": None if self.realized_pnl is None else str(self.realized_pnl),
                "opened_ts_ms": self.opened_ts_ms, "closed_ts_ms": self.closed_ts_ms, "close_time": self.close_time}

    def mark(self, book: OrderBook | None) -> dict:
        """Unrealized P&L marked at the executable exit (best bid on our side), and at mid."""
        bid = None if book is None else (book.best_yes_bid() if self.side == "yes" else book.best_no_bid())
        mid = None if book is None or book.mid() is None else (book.mid() if self.side == "yes" else ONE - book.mid())
        return {"mark_bid": None if bid is None else str(bid), "mark_mid": None if mid is None else str(mid),
                "unrealized_bid": None if bid is None else str(self.qty * bid - self.cost),
                "unrealized_mid": None if mid is None else str((self.qty * mid - self.cost).quantize(Decimal("0.0001")))}


class PaperEngine:
    def __init__(self, fees_for: Callable[[str], FeeModel], risk: RiskManager, archiver=None, notifier=None,
                 latency_ms: int = 500, starting_capital: Decimal = Decimal("10000"), cooldown_s: float = 120.0):
        self.fees_for = fees_for
        self.risk = risk
        self.archiver = archiver
        self.notifier = notifier
        self.latency_ms = latency_ms
        self.starting_capital = starting_capital
        self.cooldown_s = cooldown_s
        self.orders: dict[str, PaperOrder] = {}
        self.positions: dict[tuple[str, str], PaperPosition] = {}
        self._last_entry: dict[tuple[str, str], float] = {}
        self._pending: set[tuple[str, str]] = set()
        self._tasks: set[asyncio.Task] = set()

    # ---------- accounting ----------
    def realized_today(self) -> Decimal:
        today = datetime.now(timezone.utc).date()
        tot = ZERO
        for p in self.positions.values():
            if p.status == "settled" and p.closed_ts_ms and \
                    datetime.fromtimestamp(p.closed_ts_ms / 1000, timezone.utc).date() == today:
                tot += p.realized_pnl or ZERO
        return tot

    def exposure(self) -> Exposure:
        e = Exposure()
        for p in self.positions.values():
            if p.status != "open":
                continue
            e.by_event[p.event_ticker] = e.by_event.get(p.event_ticker, ZERO) + p.cost
            e.by_market_side[(p.ticker, p.side)] = e.by_market_side.get((p.ticker, p.side), ZERO) + p.cost
            e.total_crypto += p.cost
        for o in self.orders.values():   # pending orders count against limits too
            if o.status == "pending":
                risk = o.qty * (o.limit_price + Decimal("0.02"))
                e.by_event[o.event_ticker] = e.by_event.get(o.event_ticker, ZERO) + risk
                e.by_market_side[(o.ticker, o.side)] = e.by_market_side.get((o.ticker, o.side), ZERO) + risk
                e.total_crypto += risk
        e.realized_today = self.realized_today()
        return e

    def summary(self) -> dict:
        realized = sum((p.realized_pnl or ZERO for p in self.positions.values() if p.status == "settled"), ZERO)
        open_cost = sum((p.cost for p in self.positions.values() if p.status == "open"), ZERO)
        settled = [p for p in self.positions.values() if p.status == "settled"]
        wins = sum(1 for p in settled if (p.realized_pnl or ZERO) > 0)
        # equity curve / drawdown on realized P&L in settlement order
        eq, peak, mdd = self.starting_capital, self.starting_capital, ZERO
        for p in sorted(settled, key=lambda x: x.closed_ts_ms or 0):
            eq += p.realized_pnl or ZERO
            peak = max(peak, eq)
            mdd = max(mdd, peak - eq)
        fees = sum((o.fees for o in self.orders.values()), ZERO)
        return {"simulated": True, "starting_capital": str(self.starting_capital),
                "cash": str(self.starting_capital + realized - open_cost), "realized_pnl": str(realized),
                "realized_today": str(self.realized_today()), "open_cost": str(open_cost),
                "open_positions": sum(1 for p in self.positions.values() if p.status == "open"),
                "settled_positions": len(settled), "wins": wins,
                "orders": len(self.orders), "fees_paid": str(fees), "max_drawdown_realized": str(mdd),
                "kill_switch": self.risk.kill_switch}

    # ---------- orders ----------
    @staticmethod
    def make_client_order_id(decision_id: str, ticker: str, side: str) -> str:
        return "kqtp-" + hashlib.sha1(f"{decision_id}|{ticker}|{side}".encode()).hexdigest()[:24]

    def can_enter(self, ticker: str, side: str) -> tuple[bool, str | None]:
        key = (ticker, side)
        if self.risk.kill_switch:
            return False, "emergency stop engaged"
        if key in self._pending:
            return False, "order already pending for this market/side"
        last = self._last_entry.get(key)
        if last and time.time() - last < self.cooldown_s:
            return False, f"cooldown {self.cooldown_s:.0f}s after previous entry"
        return True, None

    async def submit(self, d: Decision, market: Market, get_book: Callable[[str], OrderBook | None],
                     wait: bool = False) -> PaperOrder | None:
        if d.action != "TRADE" or not d.side:
            return None
        ok, why = self.can_enter(d.ticker, d.side)
        if not ok:
            return None
        cid = self.make_client_order_id(d.id, d.ticker, d.side)
        if cid in self.orders:  # idempotent: same decision never creates a second order
            return self.orders[cid]
        o = PaperOrder(cid, d.id, d.ticker, d.event_ticker, d.asset, d.side, Decimal(d.qty), Decimal(d.entry_price),
                       decision_snapshot={"model_version": __import__("kqt.strategies.digital", fromlist=["VERSION"]).VERSION,
                                          "prob_yes": d.prob_yes, "uncertainty": d.uncertainty,
                                          "cons_ev_per_contract": d.cons_ev_per_contract,
                                          "avg_price_expected": d.avg_price, "explanation": d.explanation[:1000]})
        self.orders[cid] = o
        self._pending.add((d.ticker, d.side))
        self._last_entry[(d.ticker, d.side)] = time.time()
        self._archive_order(o)
        t = asyncio.create_task(self._fill_later(o, market, get_book))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        if wait:
            await t
        return o

    async def _fill_later(self, o: PaperOrder, market: Market, get_book) -> None:
        try:
            await asyncio.sleep(self.latency_ms / 1000)
            self.fill_now(o, market, get_book(o.ticker))
        finally:
            self._pending.discard((o.ticker, o.side))

    def fill_now(self, o: PaperOrder, market: Market, book: OrderBook | None) -> PaperOrder:
        if o.status != "pending":
            return o
        if self.risk.kill_switch:
            return self._finish(o, "cancelled", "emergency stop engaged before fill")
        if book is None or not book.synced:
            return self._finish(o, "rejected", "book unavailable at fill time")
        secs = (market.close_ts or 0) - time.time()
        exp = self.exposure()
        # remove our own pending reservation before re-checking risk
        rc = self.risk.check(event_ticker=o.event_ticker, ticker=o.ticker, side=o.side, proposed_risk=ZERO,
                             secs_to_close=secs, exposure=_without(exp, o))
        if not rc.ok:
            return self._finish(o, "rejected", "risk: " + "; ".join(rc.reasons))
        est = book.walk(o.side, o.qty, limit_price=o.limit_price)
        if est.filled <= 0:
            return self._finish(o, "rejected", f"no displayed depth at ≤ {o.limit_price} after latency")
        fees = self.fees_for(market.series_ticker)
        levels = [(lv.price, lv.size.to_integral_value()) for lv in est.levels if lv.size.to_integral_value() > 0]
        # size down to fit the remaining risk room after cent rounding
        while levels:
            cash, fee = fees.fill_cost_levels(levels)
            if cash <= rc.max_additional_risk:
                break
            p, q = levels[-1]
            levels[-1] = (p, q - 1)
            if levels[-1][1] <= 0:
                levels.pop()
        if not levels:
            return self._finish(o, "rejected", "risk room insufficient for one contract")
        cash, fee = fees.fill_cost_levels(levels)
        filled = sum((q for _, q in levels), ZERO)
        o.filled_qty, o.fees, o.cash_out = filled, fee, cash
        o.avg_price = ((cash - fee) / filled).quantize(Decimal("0.0001"))
        now = int(time.time() * 1000)
        # per-level rows carry the unrounded trade fee; the order row carries the cent-aligned total fee
        for (p, q), f in zip(levels, fees.level_trade_fees(levels)):
            if self.archiver:
                self.archiver.put("paper_fills", {"client_order_id": o.client_order_id, "ticker": o.ticker,
                                                  "side": o.side, "qty": str(q), "price": str(p), "fee": str(f),
                                                  "simulated": True, "ts_ms": now})
        pos = self.positions.get((o.ticker, o.side))
        if pos is None or pos.status != "open":
            pos = PaperPosition(o.ticker, o.side, o.asset, o.event_ticker,
                                market.close_time.isoformat() if market.close_time else "")
            self.positions[(o.ticker, o.side)] = pos
        pos.qty += filled
        pos.cost += cash
        pos.fees += fee
        self._archive_pos(pos)
        status = "filled" if filled >= o.qty else "partial"
        self._finish(o, status, None if status == "filled" else f"IOC remainder {o.qty - filled} cancelled")
        if self.notifier:
            from ..notify.notifier import Notification
            asyncio.ensure_future(self.notifier.send(Notification(
                "fill", f"Paper fill: {o.side.upper()} {o.ticker}",
                f"{status.upper()} {filled}/{o.qty} @ avg {o.avg_price} (fees {fee}, cash {cash}). SIMULATED.",
                dedupe_key=f"fill:{o.client_order_id}")))
        return o

    def _finish(self, o: PaperOrder, status: str, reason: str | None) -> PaperOrder:
        o.status = status
        o.reject_reason = reason
        o.updated_ts_ms = int(time.time() * 1000)
        self._archive_order(o)
        if status in ("rejected", "cancelled") and self.notifier:
            from ..notify.notifier import Notification
            asyncio.ensure_future(self.notifier.send(Notification(
                "reject" if status == "rejected" else "cancel", f"Paper order {status}: {o.ticker}",
                f"{o.side.upper()} ×{o.qty} ≤ {o.limit_price}: {reason}", dedupe_key=f"{status}:{o.client_order_id}")))
        return o

    def cancel_all_pending(self, reason: str) -> int:
        n = 0
        for o in self.orders.values():
            if o.status == "pending":
                self._finish(o, "cancelled", reason)
                self._pending.discard((o.ticker, o.side))
                n += 1
        return n

    # ---------- settlement ----------
    def settle(self, ticker: str, result: str) -> list[PaperPosition]:
        out = []
        if result not in ("yes", "no"):
            return out
        for (t, side), p in self.positions.items():
            if t != ticker or p.status != "open":
                continue
            p.payout = p.qty if side == result else ZERO
            p.realized_pnl = p.payout - p.cost
            p.status = "settled"
            p.closed_ts_ms = int(time.time() * 1000)
            self._archive_pos(p)
            out.append(p)
        return out

    def open_tickers(self) -> set[str]:
        return {t for (t, _), p in self.positions.items() if p.status == "open"}

    # ---------- persistence ----------
    def _archive_order(self, o: PaperOrder):
        if self.archiver:
            self.archiver.put("paper_orders", o.to_row())

    def _archive_pos(self, p: PaperPosition):
        if self.archiver:
            self.archiver.put("paper_positions", p.to_row())

    def load(self, engine) -> None:
        """Restore positions/orders after restart so limits and P&L survive."""
        from sqlalchemy import select
        from ..storage import schema as S
        with engine.connect() as c:
            for r in c.execute(select(S.paper_positions)).mappings():
                p = PaperPosition(r["ticker"], r["side"], r["asset"], r["event_ticker"], r["close_time"] or "",
                                  Decimal(r["qty"]), Decimal(r["cost"]), Decimal(r["fees"]), r["status"],
                                  None if r["payout"] is None else Decimal(r["payout"]),
                                  None if r["realized_pnl"] is None else Decimal(r["realized_pnl"]),
                                  r["opened_ts_ms"], r["closed_ts_ms"])
                self.positions[(p.ticker, p.side)] = p
            for r in c.execute(select(S.paper_orders)).mappings():
                o = PaperOrder(r["client_order_id"], r["decision_id"], r["ticker"], (r["data"] or {}).get("event_ticker", ""),
                               r["asset"], r["side"],
                               Decimal(r["qty"]), Decimal(r["limit_price"]),
                               "cancelled" if r["status"] == "pending" else r["status"],
                               Decimal(r["filled_qty"] or 0), None if r["avg_price"] is None else Decimal(r["avg_price"]),
                               Decimal(r["fees"] or 0), ZERO, r["reject_reason"], r["created_ts_ms"], r["updated_ts_ms"],
                               True, r["data"] or {})
                self.orders[o.client_order_id] = o


def _without(e: Exposure, o: PaperOrder) -> Exposure:
    risk = o.qty * (o.limit_price + Decimal("0.02"))
    e.by_event[o.event_ticker] = e.by_event.get(o.event_ticker, ZERO) - risk
    e.by_market_side[(o.ticker, o.side)] = e.by_market_side.get((o.ticker, o.side), ZERO) - risk
    e.total_crypto -= risk
    return e
