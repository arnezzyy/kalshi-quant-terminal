"""P7 — signal research, incremental-value tests only.

Each signal is judged by whether ADDING it to the market+model stacking model improves out-of-sample log loss
(walk-forward, event-hour clustered CI) — never by in-sample fit or theoretical appeal.
"""
from __future__ import annotations

import numpy as np

from . import evaluation as E
from .cheap_vs_underpriced import logit


# ----------------------------------------------------------------------------- momentum / mean reversion
def strike_direction(P: dict) -> np.ndarray:
    """+1 if an UP move raises P(YES) (greater), −1 if it lowers it (less); for brackets, toward the bracket."""
    st = P["strike_type"]
    d = np.where(np.isin(st, ["greater", "greater_or_equal"]), 1.0, np.where(np.isin(st, ["less", "less_or_equal"]), -1.0, 0.0))
    b = st == "between"
    center = (np.asarray(P["floor"], float) + np.asarray(P["cap"], float)) / 2
    d[b] = np.sign(center[b] - P["s0"][b])
    return d


def momentum_features(P: dict, minute_ts: np.ndarray, close: np.ndarray, sigma_min: np.ndarray,
                      lags=(1, 5, 15, 30)) -> dict[str, np.ndarray]:
    """Point-in-time returns of the official index over the last k minutes ending at the decision minute,
    vol-normalised and signed by strike direction."""
    j = np.searchsorted(minute_ts, P["decision_ts"] - 60_000, side="right") - 1     # bar closed ≤ decision
    d = strike_direction(P)
    out = {}
    for k in lags:
        jk = j - k
        ok = (j >= 0) & (jk >= 0)
        r = np.full(len(j), np.nan)
        r[ok] = np.log(close[j[ok]] / close[jk[ok]])
        out[f"mom_{k}m"] = d * r / (sigma_min * np.sqrt(k))
    out["reversal_1v15"] = -(out["mom_1m"] * np.sign(out["mom_15m"]))
    return out


def _fit_logit(X, y, iters=60):
    beta = np.zeros(X.shape[1])
    for _ in range(iters):
        mu = 1 / (1 + np.exp(-X @ beta))
        W = np.clip(mu * (1 - mu), 1e-9, None)
        step = np.linalg.solve(X.T @ (X * W[:, None]) + 1e-6 * np.eye(X.shape[1]), X.T @ (y - mu))
        beta += step
        if np.abs(step).max() < 1e-9:
            break
    return beta


def incremental_feature_test(Q: dict, feats: dict[str, np.ndarray], folds, B: int = 800) -> dict:
    """Base: y ~ 1 + logit(mid) + (logit(model) − logit(mid)). Extended: + standardized features.
    Walk-forward OOS; Δ log loss = base − extended (> 0 ⇒ the signal adds information)."""
    x1 = logit(Q["mid"])
    x2 = logit(Q["p_model"]) - x1
    F = np.column_stack([np.nan_to_num(v) for v in feats.values()]) if feats else np.zeros((len(x1), 0))
    ts, y = Q["decision_ts"], Q["y"].astype(float)
    d_all, cl_all, n_folds = [], [], 0
    for f in folds:
        tr = (ts >= f.train[0]) & (ts < f.train[1])
        te = (ts >= f.test[0]) & (ts < f.test[1])
        if tr.sum() < 500 or te.sum() < 100:
            continue
        mu, sd = F[tr].mean(0), F[tr].std(0) + 1e-12
        Fz = np.clip((F - mu) / sd, -5, 5)
        Xb = np.column_stack([np.ones_like(x1), x1, x2])
        Xe = np.column_stack([Xb, Fz])
        bb, be = _fit_logit(Xb[tr], y[tr]), _fit_logit(Xe[tr], y[tr])
        pb, pe = 1 / (1 + np.exp(-Xb[te] @ bb)), 1 / (1 + np.exp(-Xe[te] @ be))
        d_all.append(E.row_log_loss(pb, y[te]) - E.row_log_loss(pe, y[te]))
        cl_all.append(Q["cluster"][te])
        n_folds += 1
    if not d_all:
        return {"insufficient": True}
    d, cl = np.concatenate(d_all), np.concatenate(cl_all)
    return {"features": list(feats), "folds": n_folds, "oos_rows": int(len(d)),
            "delta_logloss_ci": E.cluster_bootstrap(d, cl, B=B)}


# ----------------------------------------------------------------------------- macro event study
def macro_event_study(minute_ts: np.ndarray, close: np.ndarray, events_ms: list[int], pre: int = 30,
                      post: int = 60, B: int = 2000, seed: int = 0, valid: np.ndarray | None = None) -> dict:
    """Realized variance of 1-minute returns in [−pre, +post] min around each event vs the SAME hour-of-week
    window on the 4 surrounding non-event weeks. Ratio > 1 ⇒ elevated volatility around releases."""
    r2 = np.r_[np.nan, np.diff(np.log(close))] ** 2
    if valid is not None:                      # forward-filled minutes are not observations (would look like 0 vol)
        ok = np.asarray(valid, bool)
        r2[~(ok & np.r_[False, ok[:-1]])] = np.nan

    def window_rv(t0):
        a = np.searchsorted(minute_ts, t0 - pre * 60_000)
        b = np.searchsorted(minute_ts, t0 + post * 60_000)
        seg = r2[a:b]
        return float(np.nanmean(seg)) if np.isfinite(seg).sum() >= (pre + post) * 0.8 else np.nan
    ev, base = [], []
    W = 7 * 86_400_000
    for t in events_ms:
        e = window_rv(t)
        # control windows must not themselves contain (or sit within 1 day of) an event
        ctrl = [window_rv(t + k * W) for k in (-2, -1, 1, 2)
                if all(abs(t + k * W - e2) > 86_400_000 for e2 in events_ms)]
        ctrl = [c for c in ctrl if np.isfinite(c)]
        if np.isfinite(e) and ctrl:
            ev.append(e)
            base.append(np.mean(ctrl))
    if len(ev) < 3:
        return {"n_events": len(ev), "insufficient": True}
    ratio = np.array(ev) / np.array(base)
    rng = np.random.default_rng(seed)
    boot = [np.mean(ratio[rng.integers(0, len(ratio), len(ratio))]) for _ in range(B)]
    return {"n_events": len(ev), "mean_ratio": float(ratio.mean()), "ci": [float(np.quantile(boot, .025)),
            float(np.quantile(boot, .975))], "per_event_ratio": [float(x) for x in ratio]}


# ----------------------------------------------------------------------------- cross-strike (Tier Q)
def cross_strike_verticals(Q: dict, next_quote, fee_fn) -> dict:
    """For every (event, decision) and adjacent 'greater' strikes K1 < K2: is buying YES(K1) at ask + NO(K2) at
    (1 − bid) below $1 after fees? Payoff ≥ $1 in every state, so profit is locked IF both legs fill at the next
    minute's quotes. Reports frequency and next-minute executable value (top-of-book only, size unknown)."""
    keys = np.char.add(Q["event"].astype(str), np.char.add("|", Q["decision_ts"].astype(str)))
    found, executable, locked = 0, 0, []
    for k in np.unique(keys):
        m = np.nonzero((keys == k) & np.isin(Q["strike_type"], ["greater", "greater_or_equal"]))[0]
        if len(m) < 2:
            continue
        m = m[np.argsort(Q["floor"][m])]
        for a, b in zip(m[:-1], m[1:]):
            c = Q["ask"][a] + (1 - Q["bid"][b])
            c += fee_fn(np.array([Q["ask"][a]]))[0] + fee_fn(np.array([1 - Q["bid"][b]]))[0]
            if c < 1:
                found += 1
                qa = next_quote(Q["ticker"][a], int(Q["decision_ts"][a]))
                qb = next_quote(Q["ticker"][b], int(Q["decision_ts"][b]))
                if qa and qb:
                    c2 = qa[0] + (1 - qb[1]) + fee_fn(np.array([qa[0]]))[0] + fee_fn(np.array([1 - qb[1]]))[0]
                    if c2 < 1:
                        executable += 1
                        locked.append(1 - c2)
    return {"violations_at_decision": found, "still_executable_next_minute": executable,
            "mean_locked_edge": float(np.mean(locked)) if locked else None,
            "note": "top-of-book only: displayed size unknown, so multi-leg fills are not guaranteed"}


# ----------------------------------------------------------------------------- microstructure (own archive)
def top_of_book_imbalance(rows: list[dict], horizon_ms: int = 300_000) -> dict:
    """rows: market_summaries (ts_ms, ticker, yes_bid, yes_ask, yes_bid_size, yes_ask_size). Correlation between
    top-of-book size imbalance and the mid change over the next `horizon_ms`."""
    from collections import defaultdict
    by = defaultdict(list)
    for r in rows:
        if r["yes_bid"] and r["yes_ask"] and r["yes_bid_size"] and r["yes_ask_size"]:
            by[r["ticker"]].append(r)
    imb, dmid, cl = [], [], []
    for t, rs in by.items():
        rs.sort(key=lambda r: r["ts_ms"])
        ts = np.array([r["ts_ms"] for r in rs])
        mid = np.array([(float(r["yes_bid"]) + float(r["yes_ask"])) / 2 for r in rs])
        bs = np.array([float(r["yes_bid_size"]) for r in rs])
        as_ = np.array([float(r["yes_ask_size"]) for r in rs])
        j = np.searchsorted(ts, ts + horizon_ms)
        ok = j < len(ts)
        imb += list(((bs - as_) / (bs + as_))[ok])
        dmid += list((mid[j[ok]] - mid[ok]))
        cl += [t] * int(ok.sum())
    if len(imb) < 200:
        return {"n": len(imb), "insufficient": True}
    imb, dmid = np.array(imb), np.array(dmid)
    corr = float(np.corrcoef(imb, dmid)[0, 1])
    ci = E.cluster_bootstrap(imb * dmid, np.array(cl))
    return {"n": len(imb), "tickers": len(by), "corr": corr, "mean_imb_x_dmid_ci": ci}
