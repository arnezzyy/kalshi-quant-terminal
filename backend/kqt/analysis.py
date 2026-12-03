"""Continuous per-asset market-condition analysis (Phase D).

Pure functions over data the terminal already holds: official CF RTI ticks, live Kalshi books, taker trades, the news/
macro risk state and the volatility estimate. Output separates OBSERVATIONS (what the data shows now) from any
predictive claim — Stage 2 found that momentum / mean-reversion features added no out-of-sample information, so none of
these indicators is treated as evidence of a profitable trade.
"""
from __future__ import annotations

import math

import numpy as np

NO_PREDICTION = ("Observations only. Stage 2 found no out-of-sample predictive value in momentum or mean-reversion "
                 "features; nothing here is a trade signal.")
ANN = math.sqrt(365 * 24 * 60)          # 1-minute returns → annualized


def minute_closes(ticks: list[tuple[int, float]]) -> tuple[np.ndarray, np.ndarray]:
    """(ts_ms, value) ticks → (minute_ts_s, close) arrays (last tick per minute)."""
    if not ticks:
        return np.array([], np.int64), np.array([])
    ts = np.asarray([t for t, _ in ticks], np.int64) // 60000
    v = np.asarray([x for _, x in ticks], float)
    last = np.r_[ts[1:] != ts[:-1], True]
    return ts[last] * 60, v[last]


def _ret(c: np.ndarray, k: int) -> float | None:
    return float(math.log(c[-1] / c[-1 - k])) if len(c) > k and c[-1 - k] > 0 else None


def price_features(m_ts: np.ndarray, close: np.ndarray) -> dict:
    out: dict = {"n_minutes": int(len(close))}
    if len(close) < 20:
        out["insufficient"] = True
        return out
    r = np.diff(np.log(close))
    out["price"] = float(close[-1])
    for k in (5, 15, 60):
        out[f"ret_{k}m"] = _ret(close, k)
    vol15 = float(np.std(r[-15:])) if len(r) >= 15 else None
    vol_long = float(np.std(r[-240:])) if len(r) >= 60 else None
    out["vol_15m_ann"] = vol15 * ANN if vol15 else None
    out["vol_long_ann"] = vol_long * ANN if vol_long else None
    out["vol_ratio"] = (vol15 / vol_long) if vol15 and vol_long else None
    if len(r) >= 75:                                     # percentile of current 15m vol among trailing 15m windows
        roll = np.array([np.std(r[i - 15:i]) for i in range(15, len(r) + 1)])
        out["vol_pct"] = float((roll < roll[-1]).mean())
    sig = vol_long or vol15
    out["momentum_z_15m"] = (out["ret_15m"] / (sig * math.sqrt(15))) if out.get("ret_15m") is not None and sig else None
    seg = close[-61:]
    path = float(np.sum(np.abs(np.diff(seg))))
    out["efficiency_60m"] = float(abs(seg[-1] - seg[0]) / path) if path > 0 else None   # Kaufman efficiency ratio
    rr = r[-120:]
    out["autocorr_1m"] = float(np.corrcoef(rr[:-1], rr[1:])[0, 1]) if len(rr) >= 30 and np.std(rr) > 0 else None
    return out


def book_features(rows: list[dict]) -> dict:
    """rows: live markets of one asset with spread, depth_yes/no, imbalance, mid (two-sided only)."""
    two = [r for r in rows if r.get("spread") is not None]
    if not rows:
        return {"markets": 0}
    sp = [float(r["spread"]) for r in two]
    near = [r for r in two if r.get("mid") is not None and 0.1 <= r["mid"] <= 0.9]
    imb = [r["imbalance"] for r in near if r.get("imbalance") is not None]
    return {"markets": len(rows), "two_sided": len(two), "two_sided_share": len(two) / len(rows),
            "median_spread": float(np.median(sp)) if sp else None,
            "near_money": len(near),
            "near_money_median_spread": float(np.median([float(r["spread"]) for r in near])) if near else None,
            "near_money_depth": float(sum(float(r.get("depth_yes") or 0) + float(r.get("depth_no") or 0) for r in near)),
            "mean_imbalance": float(np.mean(imb)) if imb else None}


def flow_features(trades: list[tuple], now_s: float, window_s: int = 600) -> dict:
    """trades: (ts_ms, yes_price, count, taker_side) for the asset's markets."""
    yes = no = 0.0
    for ts, _p, c, side in trades:
        if ts / 1000 >= now_s - window_s:
            try:
                q = float(c or 0)
            except (TypeError, ValueError):
                q = 0.0
            if side == "yes":
                yes += q
            elif side == "no":
                no += q
    tot = yes + no
    return {"window_min": window_s // 60, "taker_yes": yes, "taker_no": no,
            "pressure": (yes - no) / tot if tot else None}


def strike_distance(price: float | None, strikes: list[float], sigma_per_sqrt_s: float | None,
                    secs_to_close: float | None) -> dict:
    if price is None or not strikes:
        return {}
    k = min(strikes, key=lambda s: abs(s - price))
    out = {"nearest_strike": k, "distance_pct": (price - k) / price}
    if sigma_per_sqrt_s and secs_to_close and secs_to_close > 0:
        out["distance_sigma_to_close"] = math.log(price / k) / (sigma_per_sqrt_s * math.sqrt(secs_to_close))
    return out


def classify_conditions(pf: dict, bf: dict, news_risk: dict | None, next_event: dict | None) -> tuple[list[str], list[str]]:
    """→ (state labels, observation sentences). Thresholds are descriptive, not tuned for trading."""
    states, obs = [], []
    if pf.get("insufficient"):
        return ["warming up"], ["Not enough official benchmark history yet (needs ≥ 20 minutes)."]
    vr, vp, z, er, ac = (pf.get("vol_ratio"), pf.get("vol_pct"), pf.get("momentum_z_15m"), pf.get("efficiency_60m"),
                         pf.get("autocorr_1m"))
    if vr is not None and vr >= 1.5:
        states.append("volatility expanding")
        obs.append(f"15-min realized volatility is {vr:.1f}× the longer-run level.")
    elif vr is not None and vr <= 0.67:
        states.append("volatility contracting")
        obs.append(f"15-min realized volatility is {vr:.2f}× the longer-run level.")
    if vp is not None and vp >= 0.9 and vr is not None and vr >= 1.3:   # top decile AND well above long-run level
        states.append("volatile")
        obs.append(f"Current 15-min volatility is above {vp:.0%} of recent 15-min windows.")
    if z is not None and er is not None and abs(z) >= 1.5 and er >= 0.35:
        states.append("trending up" if z > 0 else "trending down")
        obs.append(f"15-min move is {z:+.1f}σ with a directional (efficiency {er:.2f}) 60-min path.")
    if ac is not None and ac <= -0.2:
        obs.append(f"1-min returns show negative autocorrelation ({ac:+.2f}) — choppy / reverting path.")
    if bf.get("near_money_median_spread") is not None and bf["near_money_median_spread"] >= 0.05:
        states.append("illiquid")
        obs.append(f"Near-the-money Kalshi spreads are wide (median {bf['near_money_median_spread']*100:.0f}¢).")
    elif bf.get("near_money", 0) == 0 and bf.get("markets", 0) > 0:
        states.append("illiquid")
        obs.append("No two-sided near-the-money Kalshi books right now.")
    if news_risk and (news_risk.get("block") or news_risk.get("elevated")):
        states.append("event risk")
        obs.append(f"News/macro risk: {news_risk.get('reason') or 'elevated'}.")
    if next_event:
        obs.append(f"Next scheduled event: {next_event.get('name')} in {next_event.get('mins')} min.")
    if not [s for s in states if s != "event risk"]:
        states.insert(0, "calm")
        obs.insert(0, "Volatility near its recent norm; no strong directional move.")
    return states, obs


def cross_asset_corr(series: dict[str, tuple[np.ndarray, np.ndarray]], minutes: int = 120) -> dict:
    """Correlation of 1-min log returns over the trailing window, aligned on common minutes."""
    common = None
    for ts, _ in series.values():
        s = set(ts[-minutes - 1:].tolist())
        common = s if common is None else common & s
    if not common or len(common) < 30:
        return {"insufficient": True}
    grid = np.array(sorted(common))
    names, rets = [], []
    for a, (ts, c) in series.items():
        idx = np.searchsorted(ts, grid)
        r = np.diff(np.log(c[idx]))
        if np.std(r) > 0:
            names.append(a)
            rets.append(r)
    if len(rets) < 2:
        return {"insufficient": True}
    C = np.corrcoef(np.vstack(rets))
    return {"window_min": int(len(grid) - 1), "assets": names,
            "pairs": {f"{names[i]}-{names[j]}": round(float(C[i, j]), 3)
                      for i in range(len(names)) for j in range(i + 1, len(names))}}
