"""Local L2 order book for a Kalshi binary market.

Kalshi publishes BIDS ONLY for each side: `yes` bids and `no` bids. Because YES + NO pays $1:
    best YES ask = 1 - best NO bid       (buying YES lifts resting NO bids)
    best NO  ask = 1 - best YES bid
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal

from ..util import D, ONE, ZERO


@dataclass(frozen=True)
class Level:
    price: Decimal
    size: Decimal


@dataclass(frozen=True)
class FillEstimate:
    side: str               # "yes" | "no" (contract bought)
    requested: Decimal
    filled: Decimal
    avg_price: Decimal      # average executable purchase price per contract (dollars)
    worst_price: Decimal
    cost: Decimal           # filled * avg_price
    levels: tuple[Level, ...]

    @property
    def complete(self) -> bool:
        return self.filled >= self.requested


class OrderBook:
    def __init__(self, ticker: str):
        self.ticker = ticker
        self.yes: dict[Decimal, Decimal] = {}
        self.no: dict[Decimal, Decimal] = {}
        self.clock: int | None = None
        self.last_update_s: float | None = None
        self.synced = False
        self.closed = False  # empty snapshot after determination

    # ---------- mutation ----------
    def apply_snapshot(self, yes_levels, no_levels, clock: int | None = None, ts: float | None = None) -> None:
        self.yes = {D(p): D(q) for p, q in (yes_levels or []) if D(q) > 0}
        self.no = {D(p): D(q) for p, q in (no_levels or []) if D(q) > 0}
        self.clock = clock
        self.synced = True
        self.last_update_s = ts or time.time()
        if not self.yes and not self.no and yes_levels is not None and no_levels is not None:
            pass

    def apply_delta(self, side: str, price, delta, clock: int | None = None, ts: float | None = None) -> None:
        book = self.yes if side == "yes" else self.no
        p, d = D(price), D(delta)
        new = book.get(p, ZERO) + d
        if new <= 0:
            book.pop(p, None)
        else:
            book[p] = new
        if clock is not None:
            self.clock = clock
        self.last_update_s = ts or time.time()

    def invalidate(self) -> None:
        self.synced = False

    # ---------- views ----------
    def best_yes_bid(self) -> Decimal | None:
        return max(self.yes) if self.yes else None

    def best_no_bid(self) -> Decimal | None:
        return max(self.no) if self.no else None

    def best_yes_ask(self) -> Decimal | None:
        b = self.best_no_bid()
        return None if b is None else ONE - b

    def best_no_ask(self) -> Decimal | None:
        b = self.best_yes_bid()
        return None if b is None else ONE - b

    def spread(self) -> Decimal | None:
        bid, ask = self.best_yes_bid(), self.best_yes_ask()
        return None if bid is None or ask is None else ask - bid

    def mid(self) -> Decimal | None:
        bid, ask = self.best_yes_bid(), self.best_yes_ask()
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2

    def asks(self, side: str) -> list[Level]:
        """Executable purchase levels for buying `side`, best (cheapest) first."""
        opp = self.no if side == "yes" else self.yes
        return [Level(ONE - p, q) for p, q in sorted(opp.items(), key=lambda kv: -kv[0])]

    def bids(self, side: str) -> list[Level]:
        own = self.yes if side == "yes" else self.no
        return [Level(p, q) for p, q in sorted(own.items(), key=lambda kv: -kv[0])]

    def depth(self, side: str, max_price: Decimal | None = None) -> Decimal:
        return sum((lv.size for lv in self.asks(side) if max_price is None or lv.price <= max_price), ZERO)

    def walk(self, side: str, qty: Decimal, limit_price: Decimal | None = None) -> FillEstimate:
        """Simulate a taker purchase of `qty` contracts of `side`, consuming displayed depth only."""
        remaining, cost, used = qty, ZERO, []
        worst = ZERO
        for lv in self.asks(side):
            if limit_price is not None and lv.price > limit_price:
                break
            take = min(remaining, lv.size)
            if take <= 0:
                break
            used.append(Level(lv.price, take))
            cost += take * lv.price
            worst = lv.price
            remaining -= take
            if remaining <= 0:
                break
        filled = qty - remaining
        avg = (cost / filled) if filled > 0 else ZERO
        return FillEstimate(side, qty, filled, avg, worst, cost, tuple(used))

    def imbalance(self, levels: int = 3) -> float | None:
        yb = sum(lv.size for lv in self.bids("yes")[:levels])
        nb = sum(lv.size for lv in self.bids("no")[:levels])
        tot = yb + nb
        return None if tot == 0 else float((yb - nb) / tot)

    def age_s(self) -> float | None:
        return None if self.last_update_s is None else time.time() - self.last_update_s

    def to_public(self, levels: int = 10) -> dict:
        return {
            "ticker": self.ticker, "synced": self.synced, "clock": self.clock, "age_s": self.age_s(),
            "yes_bids": [[str(l.price), str(l.size)] for l in self.bids("yes")[:levels]],
            "no_bids": [[str(l.price), str(l.size)] for l in self.bids("no")[:levels]],
            "yes_asks": [[str(l.price), str(l.size)] for l in self.asks("yes")[:levels]],
            "best_yes_bid": _s(self.best_yes_bid()), "best_yes_ask": _s(self.best_yes_ask()),
            "spread": _s(self.spread()), "imbalance": self.imbalance(),
        }


def _s(x):
    return None if x is None else str(x)
