"""P6 (cross-asset part) — BTC/ETH/SOL/XRP/HYPE events closing in the SAME hour are strongly correlated, so per-asset
caps understate joint risk. This module estimates the cross-asset correlation of horizon returns (point-in-time, from
official minute closes), simulates all events of one close time JOINTLY, and evaluates portfolio CVaR across assets.
The flat 4 % crypto cap remains a hard backstop.
"""
from __future__ import annotations

import numpy as np


def horizon_return_corr(closes: dict[str, np.ndarray], minute_ts: dict[str, np.ndarray], end_ts: int,
                        lookback_min: int = 60 * 24 * 14, step: int = 15) -> tuple[list[str], np.ndarray]:
    """Correlation of overlapping-free `step`-minute log returns over the lookback window ending at end_ts (no
    look-ahead). Assets lacking data in the window are dropped."""
    names, series = [], []
    grid = np.arange(end_ts - lookback_min * 60_000, end_ts, step * 60_000)
    for a, ts in minute_ts.items():
        idx = np.searchsorted(ts, grid, side="right") - 1
        ok = idx >= 0
        if ok.mean() < 0.9:
            continue
        px = closes[a][np.clip(idx, 0, None)]
        r = np.diff(np.log(px))
        names.append(a)
        series.append(r)
    if len(series) < 2:
        return names, np.eye(len(names))
    X = np.vstack(series)
    C = np.corrcoef(X)
    C = np.nan_to_num(C, nan=0.0)
    np.fill_diagonal(C, 1.0)
    # nearest PSD (clip eigenvalues) so the Cholesky factor exists
    w, V = np.linalg.eigh(C)
    C = (V * np.clip(w, 1e-6, None)) @ V.T
    d = np.sqrt(np.diag(C))
    return names, C / np.outer(d, d)


def joint_settlement_samples(assets: list[str], corr: np.ndarray, s0: dict, sigma_s: dict, T_s: float,
                             n: int = 20000, seed: int = 0) -> dict[str, np.ndarray]:
    """Correlated lognormal samples of each asset's settlement average (moment-matched spread per asset)."""
    from .panel import ln_params_no_obs
    rng = np.random.default_rng(seed)
    L = np.linalg.cholesky(corr)
    Z = rng.standard_normal((n, len(assets))) @ L.T
    out = {}
    for j, a in enumerate(assets):
        mu, sl = ln_params_no_obs(np.array([s0[a]]), np.array([sigma_s[a]]), np.array([T_s]))
        out[a] = np.exp(mu[0] + sl[0] * Z[:, j]) / 60.0
    return out


def portfolio_cvar(pnl_by_asset: dict[str, np.ndarray], alpha: float = 0.05) -> float:
    """CVaR (expected loss in the worst alpha tail) of the SUM of per-asset scenario P&Ls (same scenario index)."""
    total = sum(pnl_by_asset.values())
    q = np.quantile(total, alpha)
    return float(-total[total <= q].mean())
