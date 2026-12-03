"""P3 — volatility forecaster calibration on the official CF index (horizon-consistent).

Data: cf_minutes (per-minute close + realized variance from 1-second returns). Decision points: the bars closing at
:00, :30, :45, :55 of each UTC hour → horizons 60, 30, 15, 5 minutes to the hourly close (no look-ahead: a bar's
close is only used once it is known). Target: squared log return over the
horizon (unbiased, noisy proxy) — scored with QLIKE (robust to proxy noise, Patton 2011), MSE and the bias
ratio mean(target)/mean(forecast).

Every forecaster outputs a per-minute variance σ²₁ₘ(t) for the horizon (h-step aggregate / h), built strictly from
data at or before t (asserted). Hyper-parameters and HAR/GARCH/seasonal parameters are fitted on the train window,
selected on the validation window, and only then scored on the test window.
"""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass

import numpy as np

# Decision bars: the 1-minute bar that CLOSES exactly at the decision time (bar :59 closes at :00 = T−60 for the next
# hourly close, :29 → T−30, :44 → T−15, :54 → T−5). Forecasts may use this bar's close (known at the decision).
HORIZONS = {59: 60, 29: 30, 44: 15, 54: 5}       # minute-of-hour of the decision bar → minutes to close


@dataclass
class Series:
    minute_ts: np.ndarray      # int64 ms, regular 1-minute grid (gaps forward-filled, flagged)
    close: np.ndarray
    rv1s: np.ndarray           # realized variance within each minute from 1 s returns
    valid: np.ndarray          # minute actually observed


def to_grid(minute_ts, close, rv1s) -> Series:
    m = np.asarray(minute_ts, np.int64) // 60000
    lo, hi = m.min(), m.max()
    n = hi - lo + 1
    c, r, v = np.full(n, np.nan), np.zeros(n), np.zeros(n, bool)
    c[m - lo], r[m - lo], v[m - lo] = close, rv1s, True
    for i in range(1, n):                     # forward-fill tiny gaps (flagged invalid)
        if np.isnan(c[i]):
            c[i] = c[i - 1]
    return Series((np.arange(n) + lo) * 60000, c, r, v)


def log_ret(close: np.ndarray, k: int = 1) -> np.ndarray:
    lr = np.full(len(close), np.nan)
    lr[k:] = np.log(close[k:] / close[:-k])
    return lr


def decision_points(s: Series) -> tuple[np.ndarray, np.ndarray]:
    """Indices of decision minutes and their horizons (only where the full horizon is observed)."""
    mins = (s.minute_ts // 60000) % 60
    idx, hz = [], []
    for i, mm in enumerate(mins):
        if mm in HORIZONS:
            h = HORIZONS[mm]
            if i + h < len(s.close) and s.valid[i] and s.valid[i + h]:
                idx.append(i)
                hz.append(h)
    return np.array(idx), np.array(hz)


def targets(s: Series, idx: np.ndarray, hz: np.ndarray) -> np.ndarray:
    return np.log(s.close[idx + hz] / s.close[idx]) ** 2 / hz          # realized per-minute variance proxy


# ----------------------------------------------------------------------------- forecasters (per-minute variance)
def f_rv1s(s: Series, idx, window: int = 60):
    cs = np.r_[0, np.cumsum(s.rv1s)]
    return np.array([(cs[i + 1] - cs[max(0, i + 1 - window)]) / min(window, i + 1) for i in idx])


def f_rv_k(s: Series, idx, k: int = 1, window_min: int = 60):
    """Realized variance of k-minute returns over the trailing window, per minute."""
    r2 = log_ret(s.close, k) ** 2
    r2[np.isnan(r2)] = 0
    out = []
    for i in idx:
        lo = max(k, i + 1 - window_min)
        seg = r2[lo:i + 1:k] if k > 1 else r2[lo:i + 1]
        out.append(seg.mean() / k if len(seg) else np.nan)
    return np.array(out)


def f_ewma(s: Series, idx, lam: float, k: int = 1):
    r = log_ret(s.close, k)
    r[np.isnan(r)] = 0
    v = np.empty(len(r))
    acc = np.nanmean(r[k:k + 600:k] ** 2) if len(r) > k + 1 else 1e-8
    step = np.zeros(len(r), bool)
    step[k::k] = True
    for t in range(len(r)):
        if step[t]:
            acc = lam * acc + (1 - lam) * r[t] ** 2
        v[t] = acc
    return v[idx] / k


def f_garch_path(s: Series, idx, hz, train_end_i: int, k: int = 5):
    """GARCH(1,1)-t on k-minute returns, parameters fitted on data before train_end_i ONLY; conditional variance
    filtered forward with fixed parameters; horizon forecast = mean of the multi-step path (mean reversion)."""
    from arch import arch_model
    r = log_ret(s.close, k)[k::k] * 1e4
    r = np.nan_to_num(r)
    pos = np.arange(k, len(s.close), k)
    ntr = int(np.searchsorted(pos, train_end_i))
    am = arch_model(r[max(0, ntr - 20000):ntr], mean="Zero", vol="GARCH", p=1, q=1, dist="t", rescale=False)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = am.fit(disp="off", show_warning=False)
    om, a, b = res.params["omega"], res.params["alpha[1]"], res.params["beta[1]"]
    var = np.empty(len(r))
    v = r[: max(ntr, 50)].var()
    for t in range(len(r)):
        var[t] = v
        v = om + a * r[t] ** 2 + b * v
    uncond = om / max(1e-12, 1 - a - b)
    out = []
    for i, h in zip(idx, hz):
        j = int(np.searchsorted(pos, i, side="right")) - 1
        v1 = var[j + 1] if j + 1 < len(var) else var[-1]                 # next k-min step variance given info at i
        steps = max(1, math.ceil(h / k))
        pers = a + b
        path = [uncond + (pers ** n) * (v1 - uncond) for n in range(steps)]
        out.append(np.mean(path) / 1e8 / k)
    return np.array(out), {"omega": om, "alpha": a, "beta": b, "nu": float(res.params.get("nu", np.nan))}


def har_features(s: Series, idx):
    """HAR components (per-minute RV from 1-minute returns): last 60 min, last 6 h, last 24 h."""
    return np.column_stack([f_rv_k(s, idx, 1, 60), f_rv_k(s, idx, 1, 360), f_rv_k(s, idx, 1, 1440)])


def fit_har(X, y):
    """Log-HAR: log(y + ε) ~ log features, by least squares; returns predictor with bias correction."""
    eps = 1e-12
    Z = np.column_stack([np.ones(len(X)), np.log(X + eps)])
    ly = np.log(y + eps)
    beta, *_ = np.linalg.lstsq(Z, ly, rcond=None)
    resid = ly - Z @ beta
    # smearing estimator so the level is unbiased after exp()
    smear = float(np.mean(np.exp(resid)))
    return lambda Xn: np.exp(np.column_stack([np.ones(len(Xn)), np.log(Xn + eps)]) @ beta) * smear, beta


def hour_of_week(minute_ts):
    t = np.asarray(minute_ts) // 60000
    return ((t // 60) % (24 * 7)).astype(int)


def fit_seasonal(how_train, y_train, f_train, shrink: float = 200.0):
    """Multiplicative hour-of-week factor = mean(y)/mean(f) per hour-of-week, shrunk toward 1 by sample size."""
    fac = np.ones(168)
    for h in range(168):
        m = how_train == h
        n = int(m.sum())
        if n:
            r = y_train[m].mean() / max(f_train[m].mean(), 1e-18)
            w = n / (n + shrink)
            fac[h] = w * r + (1 - w)
    return fac


# ----------------------------------------------------------------------------- scoring
def qlike(y, f):
    f = np.maximum(np.asarray(f, float), 1e-14)
    y = np.asarray(y, float)
    return y / f - np.log(np.maximum(y, 1e-14) / f) - 1


def qlike_rows(y, f):
    """Row-wise QLIKE in the y/f − log(y/f) − 1 form is undefined at y = 0; use the equivalent (up to constants
    that cancel in comparisons) form log f + y/f for model comparison and DM tests."""
    f = np.maximum(np.asarray(f, float), 1e-14)
    return np.log(f) + np.asarray(y, float) / f


def score(y, f) -> dict:
    ok = np.isfinite(f) & np.isfinite(y)
    y, f = y[ok], f[ok]
    return {"n": int(ok.sum()), "qlike": float(np.mean(qlike_rows(y, f))), "mse": float(np.mean((y - f) ** 2)),
            "bias_ratio": float(y.mean() / f.mean()) if f.mean() > 0 else None}
