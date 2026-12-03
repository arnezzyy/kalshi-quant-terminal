"""P5 execution realism (Tier D = our own archive + live paper fills).

markouts            For every paper fill: mid(t + 1 m), mid(t + 5 m) from market_summaries, and the official settlement,
                    relative to the fill price (YES: mid − px; NO: (1 − mid) − px). Persistently negative short-horizon
                    markouts ⇒ adverse selection (we buy just before the price moves against us).
tierq_vs_actual     For every paper fill whose contract has backfilled Tier Q candles: the price the historical backtest
                    WOULD have assumed (next-minute candle ask / 1 − bid) vs the price actually achieved against the real
                    order book. Mean(actual − assumed) > 0 ⇒ Tier Q is optimistic by that much per contract.
"""
from __future__ import annotations

import numpy as np

from . import evaluation as E


def _last_at_or_before(ts: np.ndarray, vals: np.ndarray, t: int, max_age_ms: int):
    j = np.searchsorted(ts, t, side="right") - 1
    if j < 0 or t - ts[j] > max_age_ms:
        return None
    return vals[j]


def markouts(fills: list[dict], summaries: dict[str, tuple[np.ndarray, np.ndarray]],
             horizons_ms=(60_000, 300_000)) -> dict:
    """fills: {ticker, side, price, ts_ms, cluster, payout_per_contract|None}. summaries: ticker → (ts, mid)."""
    rows = {h: [] for h in horizons_ms}
    clus = {h: [] for h in horizons_ms}
    settle, settle_cl = [], []
    for f in fills:
        s = summaries.get(f["ticker"])
        sign_yes = f["side"] == "yes"
        for h in horizons_ms:
            if s is None:
                continue
            mid = _last_at_or_before(s[0], s[1], f["ts_ms"] + h, max_age_ms=6 * 60_000)
            if mid is None:
                continue
            val = (mid if sign_yes else 1 - mid) - f["price"]
            rows[h].append(val)
            clus[h].append(f["cluster"])
        if f.get("payout_per_contract") is not None:
            settle.append(f["payout_per_contract"] - f["price"])
            settle_cl.append(f["cluster"])
    out = {"n_fills": len(fills)}
    for h in horizons_ms:
        key = f"markout_{h // 60_000}m"
        out[key] = (E.cluster_bootstrap(np.array(rows[h]), np.array(clus[h]), B=1000)
                    if len(rows[h]) >= 20 else {"n": len(rows[h]), "insufficient": True})
    out["markout_settlement"] = (E.cluster_bootstrap(np.array(settle), np.array(settle_cl), B=1000)
                                 if len(settle) >= 20 else {"n": len(settle), "insufficient": True})
    return out


def tierq_vs_actual(fills: list[dict], next_quote) -> dict:
    """next_quote(ticker, ts_ms) → (ask, bid, volume, ts) of the first Tier Q candle after ts (as the backtest uses)."""
    diffs, cl, missing = [], [], 0
    for f in fills:
        q = next_quote(f["ticker"], int(f["ts_ms"]))
        if q is None:
            missing += 1
            continue
        assumed = q[0] if f["side"] == "yes" else 1 - q[1]
        diffs.append(f["price"] - assumed)
        cl.append(f["cluster"])
    if len(diffs) < 20:
        return {"n": len(diffs), "no_candle": missing, "insufficient": True}
    ci = E.cluster_bootstrap(np.array(diffs), np.array(cl), B=1000)
    return {"n": len(diffs), "no_candle": missing, "actual_minus_tierq_ci": ci,
            "share_actual_worse": float(np.mean(np.array(diffs) > 1e-9)),
            "interpretation": ("Tier Q optimistic" if ci["lo"] > 0 else "Tier Q conservative" if ci["hi"] < 0
                               else "no significant difference")}


def b8_from(markout: dict, tq: dict, haircut: float = 0.0) -> dict:
    """Map onto acceptance criterion B8 (execution realism)."""
    m5 = markout.get("markout_5m", {})
    insufficient = m5.get("insufficient", True) or tq.get("insufficient", True)
    return {"tier_d_insufficient": insufficient,
            "tier_d_consistent": (not tq.get("insufficient", True)) and tq["actual_minus_tierq_ci"]["lo"] <= haircut,
            "markout_significantly_negative": (not m5.get("insufficient", True)) and m5["hi"] < -haircut,
            "markout_5m": m5, "tierq_vs_actual": tq}
