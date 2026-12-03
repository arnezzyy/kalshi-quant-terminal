"""P6 — correlation-aware EVENT-level position selection.

Every candidate contract of one event is a payoff vector over the SAME settlement-average distribution: "above K"
strikes overlap, range brackets are mutually exclusive, YES/NO legs offset. Instead of buying every contract that
looks individually cheap (A-1.x behaviour), the selector
  * simulates settlement averages under the (shrunk) model distribution AND under a σ-uncertainty band,
  * greedily adds the contract with the best marginal conservative EV per $ at risk,
  * keeps a candidate only if the PORTFOLIO stays robust: EV > 0 at σ·(1−band) and σ·(1+band) (no pure vol bet
    that is only profitable if the model's σ is right), CVaR₉₅ loss ≤ cap, max loss ≤ event cap,
  * caps |vol sensitivity| = |EV(σ⁺) − EV(σ⁻)| (one net volatility view per event, bounded).
"""
from __future__ import annotations

import numpy as np


def payoff_matrix(samples: np.ndarray, contracts: list[dict]) -> np.ndarray:
    """contracts: {strike_type, floor, cap, side}; returns S×N matrix of $1 payoffs per contract."""
    out = np.zeros((len(samples), len(contracts)))
    for j, c in enumerate(contracts):
        st, lo, hi = c["strike_type"], c.get("floor"), c.get("cap")
        if st in ("greater", "greater_or_equal"):
            yes = samples > lo
        elif st in ("less", "less_or_equal"):
            yes = samples < hi
        else:
            yes = (samples >= lo) & (samples <= hi)
        out[:, j] = yes if c["side"] == "yes" else ~yes
    return out


def select_event(contracts: list[dict], samples_mid: np.ndarray, samples_lo: np.ndarray, samples_hi: np.ndarray,
                 event_cap: float = 200.0, cvar_cap: float = 100.0, max_vol_sensitivity: float = 25.0,
                 min_marginal_ev: float = 0.0) -> list[int]:
    """contracts carry `cost` (all-in $ per contract incl. fees) and `qty`. Returns indices to buy."""
    if not contracts:
        return []
    Pm, Pl, Ph = (payoff_matrix(s, contracts) for s in (samples_mid, samples_lo, samples_hi))
    cost = np.array([c["cost"] for c in contracts])
    qty = np.array([c["qty"] for c in contracts], float)
    chosen: list[int] = []
    pnl_m = np.zeros(len(samples_mid))
    pnl_l = np.zeros(len(samples_lo))
    pnl_h = np.zeros(len(samples_hi))
    spent = 0.0
    remaining = set(range(len(contracts)))
    while remaining:
        best, best_score = None, min_marginal_ev
        for j in remaining:
            add = qty[j] * (Pm[:, j] - cost[j])
            ev_marg = add.mean()
            risk = qty[j] * cost[j]
            if spent + risk > event_cap:
                continue
            add_l = qty[j] * (Pl[:, j] - cost[j])
            add_h = qty[j] * (Ph[:, j] - cost[j])
            # each contract must be profitable ON ITS OWN MARGIN across the whole σ band — otherwise a pure
            # volatility bet can piggyback on the cushion of an earlier, genuinely robust position
            if add_l.mean() <= 0 or add_h.mean() <= 0:
                continue
            new_m = pnl_m + add
            new_l = pnl_l + add_l
            new_h = pnl_h + add_h
            if abs(new_h.mean() - new_l.mean()) > max_vol_sensitivity:
                continue
            q05 = np.quantile(new_m, 0.05)
            cvar = -new_m[new_m <= q05].mean()
            if cvar > cvar_cap:
                continue
            score = ev_marg / risk
            if score > best_score:
                best, best_score = j, score
        if best is None:
            break
        chosen.append(best)
        remaining.discard(best)
        pnl_m += qty[best] * (Pm[:, best] - cost[best])
        pnl_l += qty[best] * (Pl[:, best] - cost[best])
        pnl_h += qty[best] * (Ph[:, best] - cost[best])
        spent += qty[best] * cost[best]
    return chosen
