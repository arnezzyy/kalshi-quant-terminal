"""P2 evaluation framework — built before any model tuning, so the yardstick cannot be bent to fit results.

Forecast quality:   Brier, log loss, reliability (ECE, calibration slope/intercept), Murphy decomposition,
                    skill vs the MARKET baseline (the decisive comparison for "cheap vs underpriced").
Economics:          net P&L, P&L/contract, profit factor, Sharpe per event-hour, max drawdown, hit rate,
                    realized-vs-predicted edge.
Inference:          bootstrap clustered by event-hour (strikes within one hour are one draw), Diebold–Mariano
                    with Newey–West variance, Holm correction, Hansen SPA (stationary bootstrap).
Walk-forward:       rolling folds train/validate/test with an embargo; a final lockbox never used for selection.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

EPS = 1e-6


# ====================================================================== forecast quality
def clip(p):
    return np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)


def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2))


def log_loss(p, y) -> float:
    p, y = clip(p), np.asarray(y, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def row_log_loss(p, y) -> np.ndarray:
    p, y = clip(p), np.asarray(y, float)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def reliability(p, y, bins: int = 10) -> dict:
    """Equal-width reliability table + ECE (expected calibration error)."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    table, ece = [], 0.0
    for b in range(bins):
        m = idx == b
        if not m.any():
            continue
        mp, my, n = float(p[m].mean()), float(y[m].mean()), int(m.sum())
        table.append({"bin": b, "p_mean": mp, "freq": my, "n": n})
        ece += n / len(p) * abs(mp - my)
    return {"ece": float(ece), "table": table}


def calibration_slope(p, y, iters: int = 50) -> dict:
    """Logistic recalibration y ~ a + b·logit(p) (IRLS). Perfect calibration: a = 0, b = 1. SEs from Fisher info."""
    x = np.log(clip(p) / (1 - clip(p)))
    y = np.asarray(y, float)
    if len(x) < 50 or np.std(x) < 1e-9 or y.min() == y.max():
        return {"intercept": float("nan"), "slope": float("nan"), "slope_se": float("nan"),
                "intercept_se": float("nan"), "note": "not estimable (too few rows or degenerate)"}
    X = np.column_stack([np.ones_like(x), x])
    beta = np.array([0.0, 1.0])
    for _ in range(iters):
        mu = 1 / (1 + np.exp(-X @ beta))
        W = np.clip(mu * (1 - mu), 1e-9, None)
        H = X.T @ (X * W[:, None])
        step = np.linalg.lstsq(H + 1e-9 * np.eye(2), X.T @ (y - mu), rcond=None)[0]
        beta += step
        if np.max(np.abs(step)) < 1e-8:
            break
    mu = 1 / (1 + np.exp(-X @ beta))
    cov = np.linalg.pinv(X.T @ (X * np.clip(mu * (1 - mu), 1e-9, None)[:, None]))
    se = np.sqrt(np.diag(cov))
    return {"intercept": float(beta[0]), "slope": float(beta[1]), "slope_se": float(se[1]),
            "intercept_se": float(se[0])}


def murphy(p, y, bins: int = 10) -> dict:
    rel = reliability(p, y, bins)
    ybar = float(np.mean(y))
    reliab = sum(r["n"] * (r["p_mean"] - r["freq"]) ** 2 for r in rel["table"]) / len(y)
    resol = sum(r["n"] * (r["freq"] - ybar) ** 2 for r in rel["table"]) / len(y)
    return {"reliability": reliab, "resolution": resol, "uncertainty": ybar * (1 - ybar)}


def skill_vs_baseline(loss_model: float, loss_base: float) -> float:
    """1 − L_model/L_base: > 0 means the model beats the baseline (here: the market mid)."""
    return float(1 - loss_model / loss_base) if loss_base > 0 else float("nan")


# ====================================================================== economics
def pnl_metrics(pnl_by_cluster: np.ndarray, contracts: float | None = None) -> dict:
    x = np.asarray(pnl_by_cluster, float)
    if len(x) == 0:
        return {"n_clusters": 0}
    eq = np.cumsum(x)
    dd = float(np.max(np.maximum.accumulate(np.r_[0, eq])[1:] - eq)) if len(eq) else 0.0
    gains, losses = x[x > 0].sum(), -x[x < 0].sum()
    return {"n_clusters": int(len(x)), "total": float(x.sum()), "mean": float(x.mean()),
            "sharpe_per_cluster": float(x.mean() / x.std(ddof=1)) if len(x) > 1 and x.std(ddof=1) > 0 else None,
            "profit_factor": float(gains / losses) if losses > 0 else float("inf") if gains > 0 else None,
            "max_drawdown": dd, "hit_rate": float(np.mean(x > 0)),
            "pnl_per_contract": float(x.sum() / contracts) if contracts else None}


# ====================================================================== inference
def cluster_bootstrap(values, clusters, stat=np.mean, B: int = 2000, seed: int = 0, alpha: float = 0.05,
                      weights=None) -> dict:
    """Percentile CI of `stat` over CLUSTER means/sums: resample whole clusters (event-hours) with replacement.
    For a mean statistic we resample cluster (sum, count) pairs so cluster sizes are respected."""
    v = np.asarray(values, float)
    c = np.asarray(clusters)
    uniq, inv = np.unique(c, return_inverse=True)
    sums = np.bincount(inv, weights=v)
    cnts = np.bincount(inv).astype(float)
    rng = np.random.default_rng(seed)
    k = len(uniq)
    idx = rng.integers(0, k, size=(B, k))
    boot = sums[idx].sum(1) / cnts[idx].sum(1)
    point = float(sums.sum() / cnts.sum())
    lo, hi = np.quantile(boot, [alpha / 2, 1 - alpha / 2])
    return {"point": point, "lo": float(lo), "hi": float(hi), "n_clusters": int(k), "B": B}


def newey_west_var(d: np.ndarray, lags: int | None = None) -> float:
    d = d - d.mean()
    T = len(d)
    lags = lags if lags is not None else int(math.floor(4 * (T / 100) ** (2 / 9)))
    v = float(d @ d / T)
    for l in range(1, lags + 1):
        w = 1 - l / (lags + 1)
        v += 2 * w * float(d[l:] @ d[:-l] / T)
    return max(v, 1e-18)


def diebold_mariano(loss_a, loss_b, lags: int | None = None) -> dict:
    """H0: equal expected loss. Negative statistic ⇒ A has lower loss. Two-sided normal p-value."""
    from scipy.stats import norm
    d = np.asarray(loss_a, float) - np.asarray(loss_b, float)
    T = len(d)
    stat = float(d.mean() / math.sqrt(newey_west_var(d, lags) / T))
    return {"stat": stat, "p_value": float(2 * (1 - norm.cdf(abs(stat)))), "mean_diff": float(d.mean()), "T": T}


def holm(pvals: dict[str, float], alpha: float = 0.05) -> dict[str, bool]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m, out, stop = len(items), {}, False
    for i, (k, p) in enumerate(items):
        if stop or p > alpha / (m - i):
            stop = True
            out[k] = False
        else:
            out[k] = True
    return out


def stationary_bootstrap_indices(T: int, B: int, mean_block: float, rng) -> np.ndarray:
    p = 1.0 / mean_block
    idx = np.empty((B, T), dtype=np.int64)
    idx[:, 0] = rng.integers(0, T, B)
    jumps = rng.random((B, T)) < p
    fresh = rng.integers(0, T, (B, T))
    for t in range(1, T):
        idx[:, t] = np.where(jumps[:, t], fresh[:, t], (idx[:, t - 1] + 1) % T)
    return idx


def hansen_spa(perf: np.ndarray, B: int = 2000, mean_block: float = 10.0, seed: int = 0) -> dict:
    """Hansen (2005) SPA test, consistent version. `perf` is T×K: per-period performance of K strategies RELATIVE
    to the benchmark (e.g. P&L vs no-trade = P&L). H0: no strategy beats the benchmark. Small p ⇒ at least one
    strategy has genuinely positive expected performance after accounting for ALL K tried."""
    X = np.asarray(perf, float)
    if X.ndim == 1:
        X = X[:, None]
    T, K = X.shape
    rng = np.random.default_rng(seed)
    mean = X.mean(0)
    omega = np.sqrt(np.array([newey_west_var(X[:, k]) for k in range(K)]))
    t_obs = max(0.0, float(np.max(math.sqrt(T) * mean / omega)))
    thr = -np.sqrt(2 * math.log(math.log(T))) if T > 3 else -1.0
    mu_c = np.where(math.sqrt(T) * mean / omega <= thr, 0.0, mean)   # recentering (consistent SPA)
    idx = stationary_bootstrap_indices(T, B, mean_block, rng)
    boot_means = X[idx].mean(1)                                       # B×K
    z = math.sqrt(T) * (boot_means - mu_c) / omega
    t_boot = np.maximum(0.0, z.max(1))
    return {"stat": t_obs, "p_value": float(np.mean(t_boot >= t_obs)), "K": K, "T": T}


# ====================================================================== walk-forward
@dataclass(frozen=True)
class Fold:
    k: int
    train: tuple[int, int]
    validate: tuple[int, int]
    test: tuple[int, int]


def walk_forward(start_ms: int, end_ms: int, train_days: int = 60, val_days: int = 14, test_days: int = 14,
                 step_days: int = 14, embargo_h: float = 1.0, lockbox_days: int = 30) -> dict:
    """Rolling-origin folds over [start, end − lockbox). Embargo gaps separate train/validate/test so hourly
    outcomes (which share a 1 h horizon) cannot leak across boundaries. The lockbox is returned separately and
    must only be evaluated once, on frozen candidates."""
    D, E = 86_400_000, int(embargo_h * 3_600_000)
    lock = (end_ms - lockbox_days * D, end_ms)
    folds, k, t0 = [], 0, start_ms
    while True:
        tr = (t0, t0 + train_days * D)
        va = (tr[1] + E, tr[1] + E + val_days * D)
        te = (va[1] + E, va[1] + E + test_days * D)
        if te[1] > lock[0]:
            break
        folds.append(Fold(k, tr, va, te))
        k += 1
        t0 += step_days * D
    return {"folds": folds, "lockbox": lock}


def assert_no_leakage(feature_ts_ms, decision_ts_ms) -> None:
    """Every feature used for a decision must be timestamped at or before that decision."""
    f, d = np.asarray(feature_ts_ms), np.asarray(decision_ts_ms)
    bad = int(np.sum(f > d))
    if bad:
        raise AssertionError(f"look-ahead leakage: {bad} features are timestamped after their decision")


def to_dict(x):
    return asdict(x) if hasattr(x, "__dataclass_fields__") else x
