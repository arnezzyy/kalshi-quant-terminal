"""Strategy A — probability / digital-option pricing of the 60-second settlement average.

Contract (verified from rules_primary AND against official expiration values): YES iff the simple average of
the 60 one-second CF RTI values at close-60s ... close-1s satisfies the strike condition. Inside the window, already-observed ticks are fixed.

Models (driftless martingale for the index, per-second volatility σ):
  * LN-MM  : exact first two moments of the remaining sum of lognormal ticks, matched to a lognormal.
             E[S_t]=S0, E[S_t S_u]=S0² exp(σ² min(t,u)).  Evaluated with EWMA, GARCH and realized σ.
  * T-MC   : Monte Carlo with heavy tails: Student-t horizon shock to the window start + Student-t one-second
             innovations inside the window (unit-variance scaled). One simulation per (asset, close) is reused
             for every strike of that expiry.
Ensemble = equal-weight mean (Stage 2 will calibrate weights). Uncertainty combines model dispersion,
volatility-estimation error (finite-difference dP/dσ × σ_se), and Monte Carlo error.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.stats import norm

N_WINDOW = 60
VERSION = "A-1.1"  # 1.1: verified [close-60s, close) window; GARCH horizon-averaged; MC horizon aggregation


@dataclass
class WindowState:
    s0: float                 # latest official index value
    now_ms: int
    close_ms: int
    obs_sum: float            # sum of observed ticks already inside the settlement window
    obs_count: int

    @property
    def secs_to_close(self) -> float:
        return max(0.0, (self.close_ms - self.now_ms) / 1000.0)

    def future_times(self) -> np.ndarray:
        """Seconds-from-now of the window ticks not yet observed."""
        remaining = max(0, N_WINDOW - self.obs_count)
        T = self.secs_to_close
        if remaining == 0:
            return np.array([])
        # window ticks are at close-60s ... close-1s (close tick excluded; verified vs official settlements)
        t = T - np.arange(remaining, 0, -1, dtype=float)
        return np.clip(t, 1e-3, None)


def _sum_moments(s0: float, sigma: float, t: np.ndarray) -> tuple[float, float]:
    m1 = s0 * len(t)
    tt = np.minimum.outer(t, t)
    m2 = s0 * s0 * float(np.exp(sigma * sigma * tt).sum())
    return m1, m2


_LN_CACHE: dict[tuple, tuple[float, float]] = {}


def _ln_params(ws: WindowState, sigma: float, t: np.ndarray) -> tuple[float, float]:
    """(mu, sigma) of the lognormal matched to the remaining-sum moments; strike-independent, so cached."""
    key = (ws.s0, sigma, ws.now_ms, ws.close_ms, ws.obs_count, len(t))
    hit = _LN_CACHE.get(key)
    if hit is not None:
        return hit
    m1, m2 = _sum_moments(ws.s0, sigma, t)
    v = math.log(max(m2 / (m1 * m1), 1.0 + 1e-15))
    res = (math.log(m1) - v / 2, math.sqrt(v))
    if len(_LN_CACHE) > 20000:
        _LN_CACHE.clear()
    _LN_CACHE[key] = res
    return res


def prob_avg_above(ws: WindowState, sigma: float, K: float, inclusive: bool = False) -> float:
    """P(settlement average > K) under the lognormal moment-matched model."""
    t = ws.future_times()
    n_rem = len(t)
    target = N_WINDOW * K - ws.obs_sum   # need future sum > target (when all 60 ticks arrive)
    if n_rem == 0:
        avg = ws.obs_sum / max(ws.obs_count, 1)
        return 1.0 if (avg >= K if inclusive else avg > K) else 0.0
    if target <= 0:
        return 1.0
    if sigma <= 0:
        return 1.0 if ws.s0 * n_rem > target else 0.0
    mu, sl = _ln_params(ws, sigma, t)
    return float(norm.cdf((mu - math.log(target)) / sl))


def prob_condition_ln(ws: WindowState, sigma: float, strike_type: str, lo: float | None, hi: float | None) -> float:
    if strike_type in ("greater", "greater_or_equal"):
        return prob_avg_above(ws, sigma, lo)
    if strike_type in ("less", "less_or_equal"):
        return 1.0 - prob_avg_above(ws, sigma, hi)
    if strike_type == "between":
        return max(0.0, prob_avg_above(ws, sigma, lo) - prob_avg_above(ws, sigma, hi))
    raise ValueError(strike_type)


def simulate_average_t(ws: WindowState, sigma: float, nu: float = 4.0, n_paths: int = 20000,
                       seed: int | None = None) -> np.ndarray:
    """Simulated settlement averages under heavy-tailed (Student-t) dynamics."""
    rng = np.random.default_rng(seed)
    t = ws.future_times()
    if len(t) == 0:
        return np.full(n_paths, ws.obs_sum / max(ws.obs_count, 1))
    nu = max(2.5, float(nu))
    scale = math.sqrt((nu - 2) / nu)  # unit variance t
    t0 = t[0]
    # Shock from now to the first remaining tick. The Student-t tail shape is estimated on 1-minute returns, so
    # the horizon shock is the (variance-normalised) SUM of per-minute t innovations, which correctly thins the
    # tails with horizon (CLT). Earlier versions applied a single 1-minute-shaped t draw to the whole horizon.
    m = int(min(30, max(1, math.ceil(t0 / 60.0))))
    z0 = rng.standard_t(nu, size=(m, n_paths)).sum(axis=0) * scale / math.sqrt(m)
    logS = math.log(ws.s0) + sigma * math.sqrt(t0) * z0 - 0.5 * sigma * sigma * t0
    total = np.exp(logS)
    for dt in np.diff(t):
        z = rng.standard_t(nu, size=n_paths) * scale
        logS = logS + sigma * math.sqrt(dt) * z - 0.5 * sigma * sigma * dt
        total = total + np.exp(logS)
    return (ws.obs_sum + total) / N_WINDOW


def prob_condition_samples(avgs: np.ndarray, strike_type: str, lo: float | None, hi: float | None) -> tuple[float, float]:
    if strike_type == "greater":
        hits = avgs > lo
    elif strike_type == "greater_or_equal":
        hits = avgs >= lo
    elif strike_type == "less":
        hits = avgs < hi
    elif strike_type == "less_or_equal":
        hits = avgs <= hi
    elif strike_type == "between":
        hits = (avgs >= lo) & (avgs <= hi)
    else:
        raise ValueError(strike_type)
    p = float(hits.mean())
    se = math.sqrt(max(p * (1 - p), 1e-12) / len(avgs))
    return p, se


@dataclass
class DigitalResult:
    prob_yes: float
    uncertainty: float
    members: dict
    sigma_used: float
    explanation: str


def price_contract(ws: WindowState, strike_type: str, lo: float | None, hi: float | None, *,
                   sigma_ewma: float | None, sigma_garch: float | None, sigma_realized: float | None,
                   tod: float, se_rel: float | None, t_samples: np.ndarray | None) -> DigitalResult:
    members: dict[str, float] = {}
    sigmas = {"ln_ewma": sigma_ewma, "ln_garch": sigma_garch, "ln_realized": sigma_realized}
    for name, s in sigmas.items():
        if s and s > 0:
            members[name] = prob_condition_ln(ws, s * tod, strike_type, lo, hi)
    mc_se = 0.0
    if t_samples is not None:
        p, mc_se = prob_condition_samples(t_samples, strike_type, lo, hi)
        members["t_mc"] = p
    if not members:
        raise ValueError("no volatility estimate available")
    vals = np.array(list(members.values()))
    p = float(vals.mean())
    disp = float(vals.std(ddof=0))
    base_raw = next((s for s in (sigma_ewma, sigma_garch, sigma_realized) if s), None)
    base = (base_raw or 0.0) * tod
    vol_unc = 0.0
    if se_rel and base > 0:
        up = prob_condition_ln(ws, base * (1 + se_rel), strike_type, lo, hi)
        dn = prob_condition_ln(ws, base * max(1e-6, 1 - se_rel), strike_type, lo, hi)
        vol_unc = abs(up - dn) / 2
    unc = math.sqrt(disp ** 2 + vol_unc ** 2 + mc_se ** 2)
    # minimum uncertainty floor: unvalidated model
    unc = max(unc, 0.005 if 0.0 < p < 1.0 else 0.0)
    expl = (f"Ensemble of {len(members)} models on the 60s CF-RTI settlement average; "
            f"S0={ws.s0:.6g}, {ws.secs_to_close:.0f}s to close, {ws.obs_count}/60 window ticks observed, "
            f"σ/√s={base:.3e} (tod×{tod:.2f}). Members: " +
            ", ".join(f"{k}={v:.3f}" for k, v in members.items()) +
            f". Uncertainty: dispersion {disp:.3f}, vol-estimation {vol_unc:.3f}, MC {mc_se:.3f}.")
    return DigitalResult(p, unc, members, base, expl)
