"""P5 — event-driven Tier Q backtest that reuses the LIVE decision path.

For every (event, decision minute) the engine
  1. builds an OrderBook from the historical top of book (yes bid / yes ask at the decision minute; size cap),
  2. calls the SAME `decision.engine.decide()` with the SAME FeeModel, RiskManager and Stage 1 limits,
  3. executes only at the NEXT minute's quote (latency): taker fill at that ask if ≤ the decision's limit, size
     ≤ min(order, volume traded in that minute, cap) — never inside the spread, never on a stale/absent quote,
  4. settles on Kalshi's official outcome.
Positions, event exposure and daily loss are tracked exactly as live, so the risk caps bind the same way.
Optionally an event-level selector (P6) replaces the per-contract greedy entry.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

import numpy as np

from ..config import Asset
from ..decision.engine import EngineParams, decide
from ..decision.fees import FeeModel
from ..kalshi.models import Market, SettlementRule
from ..marketdata.orderbook import OrderBook
from ..risk.limits import Exposure, RiskLimits, RiskManager

D0 = Decimal("0")


@dataclass
class BTConfig:
    size_cap: int = 50
    uncertainty: float = 0.02            # model σ of probability used by decide() (k·σ haircut)
    min_net_edge: Decimal = Decimal("0.02")
    capital: Decimal = Decimal("10000")
    max_spread: Decimal = Decimal("0.10")
    min_depth: Decimal = Decimal("1")    # Tier Q has no depth; rely on size cap + traded volume


@dataclass
class Trade:
    cluster: str
    ticker: str
    side: str
    qty: int
    price: float
    cash: float
    fee: float
    y: int
    pnl: float
    decision_ts: int
    predicted_edge: float
    p_side: float = float("nan")         # model probability that the bought side wins (for traded-subset calibration)


@dataclass
class BTResult:
    trades: list = field(default_factory=list)
    decisions: int = 0
    no_fill_stale: int = 0
    no_fill_price_moved: int = 0

    def pnl_by_cluster(self) -> dict:
        out = defaultdict(float)
        for t in self.trades:
            out[t.cluster] += t.pnl
        return dict(out)


def _market(row: dict, asset: str) -> Market:
    st = row["strike_type"]
    return Market(ticker=row["ticker"], event_ticker=row["event"], series_ticker=row["series"], asset=Asset(asset),
                  status="active", strike_type=st,
                  floor_strike=None if row["floor"] is None or np.isnan(row["floor"]) else Decimal(str(row["floor"])),
                  cap_strike=None if row["cap"] is None or np.isnan(row["cap"]) else Decimal(str(row["cap"])),
                  open_time=None, close_time=None, yes_bid=D0, yes_ask=D0, no_bid=D0, no_ask=D0, last_price=D0,
                  volume=D0, open_interest=D0, rules_primary="", rule=SettlementRule(Asset(asset), "", 60, True, "backtest"))


def run_tier_q(Q: dict, next_quote, asset: str, p_col: str = "p_model", cfg: BTConfig | None = None,
               selector=None) -> BTResult:
    """Q: market panel (see panel.attach_quotes). next_quote(ticker, decision_ts) → (ask, bid, volume, ts) of the
    first candle strictly after the decision (or None)."""
    cfg = cfg or BTConfig()
    fees = FeeModel()
    risk = RiskManager(RiskLimits(capital=cfg.capital, per_position_pct=Decimal("0.0025"), per_position_usd=Decimal("25"),
                                  event_pct=Decimal("0.02"), event_usd=Decimal("200"), daily_loss_pct=Decimal("0.02"),
                                  daily_loss_usd=Decimal("200"), correlated_crypto_pct=Decimal("0.04"),
                                  no_open_within_s=90))
    params = EngineParams(uncertainty_k=1.0, min_net_edge=cfg.min_net_edge, max_spread=cfg.max_spread,
                          min_depth=cfg.min_depth)
    res = BTResult()
    open_pos: dict[tuple[str, str], dict] = {}
    realized_by_day: dict[int, float] = defaultdict(float)
    order = np.lexsort((Q["ticker"], Q["decision_ts"]))
    settled_clusters: set = set()
    rows_by_ts = defaultdict(list)
    for i in order:
        rows_by_ts[int(Q["decision_ts"][i])].append(i)
    for ts in sorted(rows_by_ts):
        # settle everything whose event closed before this decision
        for key in [k for k, p in open_pos.items() if p["close_ts"] <= ts]:
            p = open_pos.pop(key)
            realized_by_day[p["close_ts"] // 86_400_000] += p["pnl"]
        ex = Exposure()
        for (tk, sd), p in open_pos.items():
            ex.by_event[p["event"]] = ex.by_event.get(p["event"], D0) + Decimal(str(p["cash"]))
            ex.by_market_side[(tk, sd)] = ex.by_market_side.get((tk, sd), D0) + Decimal(str(p["cash"]))
            ex.total_crypto += Decimal(str(p["cash"]))
        ex.realized_today = Decimal(str(round(realized_by_day[ts // 86_400_000], 4)))
        cands = []
        for i in rows_by_ts[ts]:
            row = {k: Q[k][i] for k in ("ticker", "event", "series", "strike_type", "floor", "cap", "bid", "ask",
                                        "close_ts", "y", p_col, "cluster")}
            b = OrderBook(row["ticker"])
            b.apply_snapshot([[f"{row['bid']:.4f}", str(cfg.size_cap)]], [[f"{1 - row['ask']:.4f}", str(cfg.size_cap)]])
            m = _market(row, asset)
            from datetime import datetime, timezone
            m.close_time = datetime.fromtimestamp(int(row["close_ts"]) / 1000, timezone.utc)
            secs = (int(row["close_ts"]) - ts) / 1000
            d = decide(m, b, float(row[p_col]), cfg.uncertainty, fees=fees, params=params, risk=risk, exposure=ex,
                       benchmark_age_s=0.5, now_s=ts / 1000, model_explanation="backtest")
            # decide() uses market.close_ts for the near-settlement gate: emulate via secs
            if d.action != "TRADE" or secs < risk.limits.no_open_within_s:
                continue
            cands.append((i, row, d))
            res.decisions += 1
        if selector is not None:
            cands = selector(cands)
        for i, row, d in cands:
            nq = next_quote(row["ticker"], ts)
            if nq is None:
                res.no_fill_stale += 1
                continue
            ask, bid, vol, _ = nq
            px = ask if d.side == "yes" else 1 - bid
            if px > float(d.entry_price) + 1e-9:
                res.no_fill_price_moved += 1
                continue
            qty = int(min(int(Decimal(d.qty)), cfg.size_cap, max(0, int(vol or 0))))
            if qty <= 0:
                res.no_fill_stale += 1
                continue
            cash, fee = fees.buy_cash_out(Decimal(qty), Decimal(f"{px:.4f}"))
            won = (row["y"] == 1) == (d.side == "yes")
            pnl = (qty if won else 0) - float(cash)
            p_side = row[p_col] if d.side == "yes" else 1 - row[p_col]
            t = Trade(row["cluster"], row["ticker"], d.side, qty, px, float(cash), float(fee), int(row["y"]), pnl, ts,
                      float(p_side) - float(cash) / qty, float(p_side))
            res.trades.append(t)
            key = (row["ticker"], d.side)
            p = open_pos.setdefault(key, {"event": row["event"], "close_ts": int(row["close_ts"]), "cash": 0.0, "pnl": 0.0})
            p["cash"] += float(cash)
            p["pnl"] += pnl
    return res


def summarize(res: BTResult, capital: float = 10000.0, folds=None) -> dict:
    from . import evaluation as E
    if not res.trades:
        return {"trades": 0, "decisions": res.decisions}
    by = res.pnl_by_cluster()
    clusters = sorted(by, key=lambda c: min(t.decision_ts for t in res.trades if t.cluster == c))
    pnl = np.array([by[c] for c in clusters])
    m = E.pnl_metrics(pnl, contracts=sum(t.qty for t in res.trades))
    real = np.array([(t.y if t.side == "yes" else 1 - t.y) - t.cash / t.qty for t in res.trades])
    cl = np.array([t.cluster for t in res.trades])
    ci_pnl = E.cluster_bootstrap(np.array([t.pnl for t in res.trades]), cl)
    top = np.sort(pnl)[::-1]
    k = max(1, int(round(0.01 * len(top))))
    won = np.array([float((t.y == 1) == (t.side == "yes")) for t in res.trades])
    p_side = np.array([t.p_side for t in res.trades])
    cal = E.calibration_slope(p_side, won)
    fold_pnl = []
    for f in folds or []:
        fold_pnl.append(sum(t.pnl for t in res.trades if f.test[0] <= t.decision_ts < f.test[1]))
    return {**m, "trades": len(res.trades), "decisions": res.decisions, "no_fill_stale": res.no_fill_stale,
            "no_fill_price_moved": res.no_fill_price_moved, "pnl_per_trade_ci": ci_pnl,
            "predicted_edge_mean": float(np.mean([t.predicted_edge for t in res.trades])),
            "realized_edge_mean": float(real.mean()), "ex_top1pct_total": float(pnl.sum() - top[:k].sum()),
            "max_event_share": float(np.max(np.abs(pnl)) / max(1e-9, np.sum(np.abs(pnl)))),
            "max_drawdown_frac": float(m["max_drawdown"] / capital),
            "realized_edge_ci": E.cluster_bootstrap(real, cl),
            "calibration_traded": {"ece": E.reliability(p_side, won)["ece"], "slope": cal.get("slope"),
                                   "slope_lo": cal.get("slope", float("nan")) - 1.96 * cal.get("slope_se", float("nan")),
                                   "slope_hi": cal.get("slope", float("nan")) + 1.96 * cal.get("slope_se", float("nan"))},
            "fold_pnl": fold_pnl,
            "positive_fold_share": float(np.mean([x > 0 for x in fold_pnl])) if fold_pnl else None}
