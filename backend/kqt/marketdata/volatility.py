"""Volatility estimation on 1-minute log returns.

Sources (in priority order):
 1. Official benchmark ticks (CF RTI) resampled to 1-minute closes.
 2. Warm-start history: CF Benchmarks history passthrough when entitled, otherwise Coinbase 1-minute candles
    labelled `reference`. Reference data is used ONLY to estimate volatility, never as a price or settlement input.

Estimators: realized (sample std), EWMA (RiskMetrics-style λ), GARCH(1,1) with Student-t innovations (arch),
plus an hour-of-day multiplicative factor and a jump/tail indicator (excess kurtosis, Student-t dof).
All volatilities are reported per sqrt(second) so they plug directly into the settlement-average models.
"""
from __future__ import annotations

import logging
import math
import warnings
from dataclasses import asdict, dataclass

import numpy as np

log = logging.getLogger("kqt.vol")

SEC_PER_MIN = 60.0


@dataclass
class VolEstimate:
    n_returns: int
    realized: float | None         # per-sqrt-second
    ewma: float | None
    garch: float | None
    garch_nu: float | None         # Student-t dof from GARCH fit
    tod_factor: float              # hour-of-day multiplier applied to forecasts
    excess_kurtosis: float | None
    se_rel: float | None           # relative standard error of the vol estimate (~1/sqrt(2n))
    source: str                    # official | reference | mixed | none
    annualized_ewma: float | None
    garch_path: list | None = None  # per-minute conditional variance forecasts, minutes 1..120 (return units²)

    def garch_for_horizon(self, secs: float) -> float | None:
        """GARCH per-sqrt-second vol averaged over the forecast path up to `secs` ahead (mean-reverting),
        instead of the 1-step-ahead value. Falls back to the 1-step value if no path is available."""
        if not self.garch_path:
            return self.garch
        m = int(min(len(self.garch_path), max(1, math.ceil(secs / 60.0))))
        return math.sqrt(sum(self.garch_path[:m]) / m / SEC_PER_MIN)

    def best(self) -> float | None:
        for v in (self.ewma, self.garch, self.realized):
            if v is not None and v > 0 and math.isfinite(v):
                return v
        return None

    def to_public(self) -> dict:
        d = asdict(self)
        d.pop("garch_path", None)
        d["garch_horizon_60m"] = self.garch_for_horizon(3600) if self.garch else None
        return d


def minute_closes(ts_ms: np.ndarray, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Last value in each UTC minute. Missing minutes are left missing (returns across gaps are dropped)."""
    if len(ts_ms) == 0:
        return np.array([]), np.array([])
    minutes = ts_ms // 60000
    idx = np.r_[np.nonzero(np.diff(minutes))[0], len(minutes) - 1]
    return minutes[idx], values[idx]


def log_returns(minutes: np.ndarray, closes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if len(closes) < 2:
        return np.array([]), np.array([])
    r = np.diff(np.log(closes))
    contiguous = np.diff(minutes) == 1
    return minutes[1:][contiguous], r[contiguous]


def ewma_vol(r: np.ndarray, lam: float = 0.97) -> float | None:
    if len(r) < 10:
        return None
    var = float(np.mean(r[:10] ** 2))
    for x in r[10:]:
        var = lam * var + (1 - lam) * x * x
    return math.sqrt(var)


def garch_vol(r: np.ndarray, horizon: int = 120) -> tuple[float | None, float | None, list | None]:
    """1-step GARCH(1,1)-t vol, Student-t dof, and the per-minute variance forecast path for `horizon` minutes."""
    if len(r) < 300:
        return None, None, None
    try:
        from arch import arch_model
        scale = 1e4  # fit in basis points for numerical stability
        am = arch_model(r[-3000:] * scale, mean="Zero", vol="GARCH", p=1, q=1, dist="t", rescale=False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = am.fit(disp="off", show_warning=False)
        f = res.forecast(horizon=horizon, reindex=False)
        path = (f.variance.values[-1] / (scale * scale)).tolist()
        v = math.sqrt(path[0])
        nu = float(res.params.get("nu", np.nan))
        if not math.isfinite(v) or v <= 0 or not all(math.isfinite(x) and x > 0 for x in path):
            return None, None, None
        return v, (nu if math.isfinite(nu) else None), path
    except Exception as e:  # noqa: BLE001
        log.debug("garch fit failed: %r", e)
        return None, None, None


def tod_factor(minutes: np.ndarray, r: np.ndarray, hour_utc: int) -> float:
    """Ratio of the RMS return in the given UTC hour to the overall RMS, shrunk toward 1 by sample size."""
    if len(r) < 600:
        return 1.0
    hours = (minutes // 60) % 24
    sel = r[hours == hour_utc]
    if len(sel) < 60:
        return 1.0
    ratio = float(np.sqrt(np.mean(sel ** 2)) / np.sqrt(np.mean(r ** 2)))
    w = len(sel) / (len(sel) + 240.0)  # shrinkage
    return float(np.clip(w * ratio + (1 - w) * 1.0, 0.5, 2.0))


def estimate(minutes: np.ndarray, r: np.ndarray, hour_utc: int, source: str) -> VolEstimate:
    n = len(r)
    if n < 10:
        return VolEstimate(n, None, None, None, None, 1.0, None, None, source if n else "none", None)
    per_s = 1.0 / math.sqrt(SEC_PER_MIN)
    realized = float(np.std(r[-240:], ddof=1)) * per_s
    ew = ewma_vol(r)
    ew = ew * per_s if ew else None
    g, nu, path = garch_vol(r)
    g = g * per_s if g else None
    k = None
    if n >= 100:
        z = r - r.mean()
        k = float(np.mean(z ** 4) / (np.mean(z ** 2) ** 2) - 3.0)
    tf = tod_factor(minutes, r, hour_utc)
    ann = ew * math.sqrt(365 * 24 * 3600) if ew else None
    return VolEstimate(n, realized, ew, g, nu, tf, k, 1.0 / math.sqrt(2 * min(n, 240)), source, ann, path)
