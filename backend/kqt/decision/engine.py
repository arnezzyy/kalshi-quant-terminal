"""Unified trade decision engine — the ONE code path used by the scanner, dashboard, paper trading,
backtesting (Stage 2) and live execution (Stage 3).

For a market and a model forecast it evaluates buying YES and buying NO against the *executable* ask
ladder (no separate spread deduction: the ask already embeds the spread), applies fees, a conservative
uncertainty haircut, risk limits and execution feasibility, and returns TRADE or NO_TRADE with reasons.
"""
from __future__ import annotations

import hashlib
import math
import time
from dataclasses import asdict, dataclass, field
from decimal import ROUND_FLOOR, Decimal

from ..kalshi.models import Market
from ..marketdata.orderbook import OrderBook
from ..risk.limits import Exposure, RiskManager
from ..util import ONE, ZERO
from .fees import FeeModel


@dataclass
class EngineParams:
    uncertainty_k: float = 1.0
    min_net_edge: Decimal = Decimal("0.01")
    max_spread: Decimal = Decimal("0.10")
    min_depth: Decimal = Decimal("5")
    max_book_age_s: float = 30.0
    max_benchmark_age_s: float = 5.0
    news_uncertainty_mult: float = 1.5


@dataclass
class SideEval:
    side: str
    prob: float                 # model probability this side wins
    prob_conservative: float    # prob − k·uncertainty (clamped)
    best_ask: str | None
    qty: str
    avg_price: str | None
    worst_price: str | None
    fees_total: str
    cash_out: str               # capital required = max loss
    break_even_prob: str | None
    ev_per_contract: str | None          # point-estimate EV (prob − all-in cost)
    cons_ev_per_contract: str | None     # conservative EV
    cons_ev_total: str
    return_on_risk: float | None
    depth_at_ask: str
    feasible: bool
    reasons: list[str] = field(default_factory=list)


@dataclass
class Decision:
    id: str
    ts_ms: int
    ticker: str
    event_ticker: str
    asset: str
    action: str                 # TRADE | NO_TRADE
    side: str | None
    qty: str
    entry_price: str | None     # limit (worst level) price for the order
    avg_price: str | None
    prob_yes: float | None
    uncertainty: float | None
    cons_ev_per_contract: str | None
    cons_ev_total: str
    capital_required: str
    max_loss: str
    secs_to_close: float
    news_risk: dict | None
    reasons: list[str]
    yes: SideEval | None
    no: SideEval | None
    rank_score: float
    live_eligible: bool = False   # Stage 1: never live-eligible
    explanation: str = ""

    def to_public(self) -> dict:
        return asdict(self)


def _q(x: Decimal) -> str:
    return str(x.quantize(Decimal("0.0001")))


def evaluate_side(side: str, prob: float, unc: float, book: OrderBook, fees: FeeModel, p: EngineParams,
                  risk_room: Decimal) -> SideEval:
    p_c = min(1.0, max(0.0, prob - p.uncertainty_k * unc))
    P_c = Decimal(repr(round(p_c, 6)))
    asks = book.asks(side)
    reasons: list[str] = []
    if not asks:
        return SideEval(side, prob, p_c, None, "0", None, None, "0", "0", None, None, None, "0", None, "0", False,
                        ["no executable ask"])
    best = asks[0].price
    depth_at_ask = asks[0].size
    # Accumulate levels while the marginal conservative EV per contract clears min_net_edge,
    # and the total max loss stays within risk room. Whole contracts only.
    qty, cash, fee_tot = ZERO, ZERO, ZERO
    levels: list[tuple[Decimal, Decimal]] = []
    for lv in asks:
        unit_out, unit_fee = fees.buy_cash_out(ONE, lv.price)
        marginal_fee = fees.trade_fee(ONE, lv.price)  # unrounded-per-contract marginal fee (no cent rounding)
        marginal_ev = P_c - lv.price - marginal_fee
        if marginal_ev < p.min_net_edge:
            break
        per_contract_risk = lv.price + marginal_fee
        remaining_room = risk_room - cash
        can = (remaining_room / per_contract_risk).to_integral_value(rounding=ROUND_FLOOR) if per_contract_risk > 0 else ZERO
        take = min(lv.size.to_integral_value(rounding=ROUND_FLOOR), can)
        if take <= 0:
            if can <= 0:
                reasons.append("risk room exhausted")
            break
        levels.append((lv.price, take))
        qty += take
        cash += take * per_contract_risk
        if take < lv.size:
            break
    # cent rounding can push total cash slightly above the room: trim whole contracts until it fits
    while levels:
        cash, fee_tot = fees.fill_cost_levels(levels)
        if cash <= risk_room:
            break
        pr, q = levels[-1]
        levels[-1] = (pr, q - 1)
        qty -= 1
        if levels[-1][1] <= 0:
            levels.pop()
    if levels:
        cash, fee_tot = fees.fill_cost_levels(levels)
        avg = (cash - fee_tot) / qty
        worst = levels[-1][0]
        all_in = cash / qty
        ev = Decimal(repr(round(prob, 6))) - all_in
        cev = P_c - all_in
        feasible = cev >= p.min_net_edge
        if not feasible:
            reasons.append(f"conservative edge {_q(cev)} < min {p.min_net_edge} after cent rounding")
        return SideEval(side, prob, p_c, str(best), str(qty), _q(avg), str(worst), _q(fee_tot), _q(cash),
                        _q(all_in), _q(ev), _q(cev), _q(cev * qty), float(cev * qty / cash) if cash else None,
                        str(depth_at_ask), feasible, reasons)
    unit_out, _ = fees.buy_cash_out(ONE, best)
    ev = Decimal(repr(round(prob, 6))) - unit_out
    cev = P_c - unit_out
    if not reasons:
        reasons.append(f"conservative edge {_q(cev)} below min {p.min_net_edge} at best ask {best}")
    return SideEval(side, prob, p_c, str(best), "0", None, None, "0", "0", _q(unit_out), _q(ev), _q(cev), "0", None,
                    str(depth_at_ask), False, reasons)


def decide(market: Market, book: OrderBook | None, prob_yes: float | None, uncertainty: float | None, *,
           fees: FeeModel, params: EngineParams, risk: RiskManager, exposure: Exposure,
           benchmark_age_s: float | None, news_risk: dict | None = None, now_s: float | None = None,
           model_explanation: str = "") -> Decision:
    now_s = now_s or time.time()
    secs = (market.close_ts - now_s) if market.close_ts else -1
    gates: list[str] = []
    if not market.rule.verified:
        gates.append(f"settlement rule unverified: {market.rule.reason}")
    if not market.supported_strike:
        gates.append(f"unsupported strike_type {market.strike_type}")
    if market.status not in ("active", "open"):
        gates.append(f"market status {market.status}")
    if benchmark_age_s is None:
        gates.append("BENCHMARK_UNAVAILABLE: no official CF Benchmarks ticks")
    elif benchmark_age_s > params.max_benchmark_age_s:
        gates.append(f"BENCHMARK_STALE: {benchmark_age_s:.1f}s > {params.max_benchmark_age_s}s")
    if prob_yes is None or uncertainty is None:
        gates.append("no model forecast")
    if book is None or not book.synced:
        gates.append("order book not synced")
    else:
        spread = book.spread()
        if spread is None:
            gates.append("one-sided/empty book")
        elif spread > params.max_spread:
            gates.append(f"spread {spread} > max {params.max_spread}")
    unc = uncertainty or 0.0
    if news_risk and news_risk.get("block"):
        gates.append(f"news risk block: {news_risk.get('reason')}")
    elif news_risk and news_risk.get("elevated"):
        unc *= params.news_uncertainty_mult

    rc = risk.check(event_ticker=market.event_ticker, ticker=market.ticker, side="yes",
                    proposed_risk=ZERO, secs_to_close=secs, exposure=exposure)
    yes_eval = no_eval = None
    if prob_yes is not None and book is not None and book.synced:
        room_y = risk.check(event_ticker=market.event_ticker, ticker=market.ticker, side="yes",
                            proposed_risk=ZERO, secs_to_close=secs, exposure=exposure).max_additional_risk
        room_n = risk.check(event_ticker=market.event_ticker, ticker=market.ticker, side="no",
                            proposed_risk=ZERO, secs_to_close=secs, exposure=exposure).max_additional_risk
        yes_eval = evaluate_side("yes", prob_yes, unc, book, fees, params, room_y)
        no_eval = evaluate_side("no", 1.0 - prob_yes, unc, book, fees, params, room_n)
        for ev in (yes_eval, no_eval):
            if ev.feasible and Decimal(ev.qty) < params.min_depth and Decimal(ev.depth_at_ask) < params.min_depth:
                ev.feasible = False
                ev.reasons.append(f"fillable {ev.qty} below min depth {params.min_depth}")
    reasons = list(gates) + ([] if rc.ok else rc.reasons)
    best = None
    for ev in (yes_eval, no_eval):
        if ev and ev.feasible and Decimal(ev.qty) > 0:
            if best is None or Decimal(ev.cons_ev_total) > Decimal(best.cons_ev_total):
                best = ev
    action = "TRADE" if (best is not None and not reasons) else "NO_TRADE"
    if action == "NO_TRADE" and best is None and not reasons:
        reasons.append("no side clears costs + uncertainty margin")
    chosen = best if action == "TRADE" else None
    did = hashlib.sha1(f"{market.ticker}|{int(now_s * 1000)}".encode()).hexdigest()[:20]
    rank = 0.0
    if chosen:
        # rank by conservative total EV, damped by execution-feasibility (spread & depth)
        spread = float(book.spread() or 0)
        rank = float(Decimal(chosen.cons_ev_total)) * (1.0 / (1.0 + 10 * spread))
    explanation = model_explanation
    if chosen:
        explanation += (f" | Buy {chosen.qty} {chosen.side.upper()} up to {chosen.worst_price} "
                        f"(avg {chosen.avg_price}); all-in break-even {chosen.break_even_prob}; "
                        f"conservative P={chosen.prob_conservative:.3f}; cons. EV/contract {chosen.cons_ev_per_contract}.")
    else:
        explanation += " | NO TRADE: " + "; ".join(reasons + [r for ev in (yes_eval, no_eval) if ev for r in ev.reasons][:4])
    return Decision(
        id=did, ts_ms=int(now_s * 1000), ticker=market.ticker, event_ticker=market.event_ticker,
        asset=market.asset.value, action=action, side=chosen.side if chosen else None,
        qty=chosen.qty if chosen else "0", entry_price=chosen.worst_price if chosen else None,
        avg_price=chosen.avg_price if chosen else None, prob_yes=prob_yes, uncertainty=unc if prob_yes is not None else None,
        cons_ev_per_contract=chosen.cons_ev_per_contract if chosen else None,
        cons_ev_total=chosen.cons_ev_total if chosen else "0",
        capital_required=chosen.cash_out if chosen else "0", max_loss=chosen.cash_out if chosen else "0",
        secs_to_close=round(secs, 1), news_risk=news_risk, reasons=reasons, yes=yes_eval, no=no_eval,
        rank_score=rank if not math.isnan(rank) else 0.0, explanation=explanation.strip(" |"),
    )
