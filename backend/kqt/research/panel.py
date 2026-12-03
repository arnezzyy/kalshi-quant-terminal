"""P1/P4 point-in-time panels built from the compact backfill.

outcome panel   (asset, close, strike, decision minute) → index state, horizon, model inputs, official outcome.
market panel    outcome panel ∩ Tier Q quotes: the executable yes bid/ask at the decision minute (last 1-minute
                candle whose end ≤ decision time; stale quotes > 5 min flagged and excluded).

Every feature is timestamped and asserted ≤ the decision time. Outcomes come only from Kalshi's official
`result` (and are cross-checked against the recomputed CF settlement in the P1 quality gate).
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from scipy.stats import norm

from ..config import BENCHMARK_INDEX, Asset
from ..strategies.digital import N_WINDOW
from .evaluation import assert_no_leakage

DECISION_MIN_BEFORE_CLOSE = (60, 30, 15, 5)
FEE_COEF = 0.07


def _duck():
    import duckdb
    return duckdb.connect()


_MIN_MATS: dict[float, np.ndarray] = {}


def _min_matrix(T_s: float) -> np.ndarray:
    m = _MIN_MATS.get(T_s)
    if m is None:
        t = T_s - np.arange(N_WINDOW, 0, -1, dtype=float)            # window ticks at close−60 s … close−1 s
        m = np.minimum.outer(t, t).ravel()
        _MIN_MATS[T_s] = m
    return m


def ln_params_no_obs(s0: np.ndarray, sigma_s: np.ndarray, T_s: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised moment-matched lognormal for log(SUM of the 60 settlement ticks), nothing observed yet (all
    decisions here are ≥ 5 min before close). E[S]=60·S0, E[S²]=S0²·Σexp(σ²·min(tᵢ,tⱼ)) ⇒ the variance term depends
    only on (σ, T) — computed once per unique pair. Matches strategies.digital exactly (tested)."""
    s0, sigma_s, T_s = (np.asarray(x, float) for x in (s0, sigma_s, T_s))
    v = np.empty(len(s0))
    for T in np.unique(T_s):
        rows = np.nonzero(T_s == T)[0]
        M = _min_matrix(float(T))
        sig_u, inv = np.unique(sigma_s[rows], return_inverse=True)
        vals = np.empty(len(sig_u))
        for a in range(0, len(sig_u), 256):                          # chunk to bound memory (256 × 3600)
            ss = sig_u[a:a + 256] ** 2
            vals[a:a + 256] = np.log(np.maximum(np.exp(np.outer(ss, M)).mean(1), 1 + 1e-15))
        v[rows] = vals[inv]
    mu = np.log(s0 * N_WINDOW) - v / 2
    return mu, np.sqrt(v)


def prob_yes(mu, sl, strike_type, floor, cap) -> np.ndarray:
    """P(YES) for vectors of contracts given per-row (mu, sl) of log(sum of window ticks)."""
    mu, sl = np.asarray(mu, float), np.asarray(sl, float)

    def above(K, m):
        return norm.cdf((mu[m] - np.log(N_WINDOW * K)) / sl[m])
    st = np.asarray(strike_type)
    lo = np.asarray(floor, float)
    hi = np.asarray(cap, float)
    p = np.full(len(mu), np.nan)
    g = np.isin(st, ["greater", "greater_or_equal"])
    p[g] = above(lo[g], g)
    l = np.isin(st, ["less", "less_or_equal"])
    p[l] = 1 - above(hi[l], l)
    b = st == "between"
    p[b] = np.clip(above(lo[b], b) - above(hi[b], b), 0, 1)
    return p


def taker_fee_per_contract(price: np.ndarray, contracts: int = 100) -> np.ndarray:
    """Official quadratic taker fee per contract for an order of `contracts` (cent-rounded on the order total)."""
    P = np.asarray(price, float)
    cost = P * contracts
    total = np.ceil((cost + FEE_COEF * contracts * P * (1 - P)) * 100 - 1e-9) / 100
    return (total - cost) / contracts


def build_outcome_panel(R: Path, asset: str, vol_fn, decision_minutes=DECISION_MIN_BEFORE_CLOSE) -> dict:
    """vol_fn(asset, decision_ts_ms[array]) → per-second σ (point-in-time) for each decision."""
    idx = BENCHMARK_INDEX[Asset(asset)]
    con = _duck()
    mk = con.execute(f"""
        SELECT ticker, event_ticker, series, strike_type, floor_strike, cap_strike, close_ts,
               CASE WHEN result='yes' THEN 1 WHEN result='no' THEN 0 ELSE NULL END y
        FROM read_parquet('{R}/markets/*/*.parquet', union_by_name=true) WHERE asset = ? AND rule_verified AND result IN ('yes','no')""",
                     [asset]).fetchnumpy()
    cl = con.execute(f"SELECT minute_ts, close FROM read_parquet('{R}/cf_minutes/*/*{idx}*.parquet', union_by_name=true) ORDER BY 1").fetchnumpy()
    m_ts, m_close = cl["minute_ts"].astype(np.int64), cl["close"].astype(float)
    rows = {k: [] for k in ("ticker", "event", "series", "close_ts", "decision_ts", "mins_to_close", "s0",
                            "strike_type", "floor", "cap", "y", "s0_ts")}
    for d in decision_minutes:
        dec = mk["close_ts"].astype(np.int64) - d * 60_000
        j = np.searchsorted(m_ts, dec, side="right") - 1          # last minute bar CLOSED at or before decision
        ok = (j >= 0) & (dec - m_ts[np.clip(j, 0, None)] <= 120_000)
        # minute bar m covers [m, m+60 s): its close is known at m+60 s → require m + 60 s ≤ decision
        bar_known = m_ts[np.clip(j, 0, None)] + 60_000
        jj = np.where(bar_known > dec, j - 1, j)
        ok &= jj >= 0
        for k_, v in (("ticker", mk["ticker"]), ("event", mk["event_ticker"]), ("series", mk["series"]),
                      ("close_ts", mk["close_ts"]), ("strike_type", mk["strike_type"]), ("floor", mk["floor_strike"]),
                      ("cap", mk["cap_strike"]), ("y", mk["y"])):
            rows[k_].append(np.asarray(v)[ok])
        rows["decision_ts"].append(dec[ok])
        rows["mins_to_close"].append(np.full(ok.sum(), d))
        rows["s0"].append(m_close[np.clip(jj, 0, None)][ok])
        rows["s0_ts"].append(m_ts[np.clip(jj, 0, None)][ok] + 60_000)
    P = {k: np.concatenate(v) for k, v in rows.items()}
    assert_no_leakage(P["s0_ts"], P["decision_ts"])
    sig = vol_fn(asset, P["decision_ts"])
    P["sigma_s"] = sig
    good = np.isfinite(sig) & (sig > 0) & np.isfinite(P["s0"])
    P = {k: v[good] for k, v in P.items()}
    mu, sl = ln_params_no_obs(P["s0"], P["sigma_s"], P["mins_to_close"] * 60.0)
    P["p_model"] = prob_yes(mu, sl, P["strike_type"], P["floor"], P["cap"])
    P["cluster"] = np.char.add(P["event"].astype(str), "")          # event-hour cluster id
    return P


def attach_quotes(R: Path, P: dict, max_stale_ms: int = 300_000) -> dict:
    """Join Tier Q quotes: last candle with end ≤ decision. Rows without a fresh two-sided quote are dropped."""
    con = _duck()
    c = con.execute(f"""SELECT ticker, end_ts, yes_bid, yes_ask FROM read_parquet('{R}/candles/*/*.parquet', union_by_name=true)
                        WHERE yes_bid IS NOT NULL AND yes_ask IS NOT NULL ORDER BY ticker, end_ts""").fetchnumpy()
    by = {}
    tick = c["ticker"]
    starts = np.r_[0, np.nonzero(tick[1:] != tick[:-1])[0] + 1, len(tick)]
    for a, b in zip(starts[:-1], starts[1:]):
        by[tick[a]] = (c["end_ts"][a:b].astype(np.int64), c["yes_bid"][a:b], c["yes_ask"][a:b])
    n = len(P["ticker"])
    bid, ask, qts = np.full(n, np.nan), np.full(n, np.nan), np.full(n, -1, np.int64)
    for i in range(n):
        q = by.get(P["ticker"][i])
        if q is None:
            continue
        j = np.searchsorted(q[0], P["decision_ts"][i], side="right") - 1
        if j >= 0 and P["decision_ts"][i] - q[0][j] <= max_stale_ms:
            bid[i], ask[i], qts[i] = q[1][j], q[2][j], q[0][j]
    ok = np.isfinite(bid) & np.isfinite(ask) & (ask > bid) & (ask <= 1) & (bid >= 0)
    Q = {k: v[ok] for k, v in P.items()}
    Q.update(bid=bid[ok], ask=ask[ok], quote_ts=qts[ok], mid=(bid[ok] + ask[ok]) / 2,
             spread=ask[ok] - bid[ok], quote_age_ms=Q["decision_ts"] - qts[ok])   # X1: freshness / liquidity filters
    assert_no_leakage(Q["quote_ts"], Q["decision_ts"])
    return Q
