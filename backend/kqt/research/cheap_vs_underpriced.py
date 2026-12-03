"""P4 — the decisive tests: is a model-"cheap" contract actually UNDERPRICED?

1. market_calibration      Is the market itself calibrated (favourite–longshot bias by price bucket)?
2. incremental_information Out-of-sample logistic stacking y ~ a + b·logit(mid) + c·(logit(model) − logit(mid)).
                           c is the model's information beyond the price; ĉ ≈ 0 ⇒ "cheap" contracts are noise.
                           Fitted on train folds, evaluated on test folds; event-hour clustered bootstrap CI for c.
3. selection_test          On the contracts a rule would BUY (at the ask, after official taker fees), compare
                           predicted edge (p − all-in cost) with realized edge (y − all-in cost): the winner's curse.
4. vol_disagreement        Implied σ from each event's quote ladder vs the model's σ; which one predicts the
                           realized settlement variance (Mincer–Zarnowitz)? "Market vol too low" is ONE hypothesis.
"""
from __future__ import annotations

import numpy as np

from . import evaluation as E
from .panel import taker_fee_per_contract


def logit(p):
    p = E.clip(p)
    return np.log(p / (1 - p))


def market_calibration(mid, y, edges=(0, .03, .07, .15, .3, .5, .7, .85, .93, .97, 1.0)) -> list[dict]:
    mid, y = np.asarray(mid, float), np.asarray(y, float)
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        m = (mid >= a) & (mid < b) if b < 1 else (mid >= a) & (mid <= b)
        if m.sum() >= 30:
            out.append({"bucket": f"{a:.2f}-{b:.2f}", "n": int(m.sum()), "mean_mid": float(mid[m].mean()),
                        "freq_yes": float(y[m].mean()), "freq_minus_mid": float(y[m].mean() - mid[m].mean())})
    return out


def fit_stack(mid, p_model, y, iters: int = 60):
    """Logistic regression y ~ a + b·logit(mid) + c·(logit(p) − logit(mid)) by IRLS."""
    x1 = logit(mid)
    x2 = logit(p_model) - x1
    X = np.column_stack([np.ones_like(x1), x1, x2])
    beta = np.array([0.0, 1.0, 0.0])
    y = np.asarray(y, float)
    for _ in range(iters):
        mu = 1 / (1 + np.exp(-X @ beta))
        W = np.clip(mu * (1 - mu), 1e-9, None)
        step = np.linalg.solve(X.T @ (X * W[:, None]) + 1e-8 * np.eye(3), X.T @ (y - mu))
        beta += step
        if np.abs(step).max() < 1e-9:
            break
    return beta


def stack_predict(beta, mid, p_model):
    x1 = logit(mid)
    return 1 / (1 + np.exp(-(beta[0] + beta[1] * x1 + beta[2] * (logit(p_model) - x1))))


def incremental_information(Q: dict, folds, B: int = 1000, seed: int = 0) -> dict:
    """Walk-forward: fit (a,b,c) on each fold's train window, predict its test window. Report pooled OOS log-loss
    improvement over the market mid, with an event-hour clustered bootstrap CI, and the per-fold c estimates."""
    ts = Q["decision_ts"]
    oos_p, oos_mid, oos_y, oos_cl, cs = [], [], [], [], []
    for f in folds:
        tr = (ts >= f.train[0]) & (ts < f.train[1])
        te = (ts >= f.test[0]) & (ts < f.test[1])
        if tr.sum() < 500 or te.sum() < 100:
            continue
        beta = fit_stack(Q["mid"][tr], Q["p_model"][tr], Q["y"][tr])
        cs.append(float(beta[2]))
        oos_p.append(stack_predict(beta, Q["mid"][te], Q["p_model"][te]))
        oos_mid.append(Q["mid"][te])
        oos_y.append(Q["y"][te])
        oos_cl.append(Q["cluster"][te])
    if not oos_p:
        return {"insufficient": True, "reason": "not enough quote data for any walk-forward fold"}
    p, mid, y, cl = map(np.concatenate, (oos_p, oos_mid, oos_y, oos_cl))
    d = E.row_log_loss(mid, y) - E.row_log_loss(p, y)            # > 0 ⇒ stacked model better than market
    ci = E.cluster_bootstrap(d, cl, B=B, seed=seed)
    # c on all data with clustered bootstrap (resample event-hours)
    uniq, inv = np.unique(Q["cluster"], return_inverse=True)
    rng = np.random.default_rng(seed)
    groups = [np.nonzero(inv == k)[0] for k in range(len(uniq))]
    c_boot = []
    for _ in range(min(B, 300)):
        pick = np.concatenate([groups[k] for k in rng.integers(0, len(groups), len(groups))])
        c_boot.append(fit_stack(Q["mid"][pick], Q["p_model"][pick], Q["y"][pick])[2])
    c_all = float(fit_stack(Q["mid"], Q["p_model"], Q["y"])[2])
    return {"oos_rows": int(len(y)), "oos_event_hours": int(len(np.unique(cl))),
            "logloss_market": E.log_loss(mid, y), "logloss_stacked": E.log_loss(p, y),
            "logloss_model_raw": None, "logloss_improvement_ci": ci, "c_per_fold": cs,
            "c_full": c_all, "c_ci": {"lo": float(np.quantile(c_boot, .025)), "hi": float(np.quantile(c_boot, .975))}}


def selection_test(Q: dict, p_col: str = "p_model", min_edge: float = 0.02, contracts: int = 100) -> dict:
    """Rule: buy YES if p − (ask + fee) ≥ min_edge; buy NO if (1−p) − (1−bid + fee) ≥ min_edge.
    Predicted vs realized edge on the selected contracts (winner's curse), clustered by event-hour."""
    p, y, bid, ask, cl = Q[p_col], Q["y"], Q["bid"], Q["ask"], Q["cluster"]
    cost_yes = ask + taker_fee_per_contract(ask, contracts)
    no_ask = 1 - bid
    cost_no = no_ask + taker_fee_per_contract(no_ask, contracts)
    buy_yes = (p - cost_yes) >= min_edge
    buy_no = (((1 - p) - cost_no) >= min_edge) & ~buy_yes
    pred = np.r_[(p - cost_yes)[buy_yes], ((1 - p) - cost_no)[buy_no]]
    real = np.r_[(y - cost_yes)[buy_yes], ((1 - y) - cost_no)[buy_no]]
    clus = np.r_[cl[buy_yes], cl[buy_no]]
    price = np.r_[ask[buy_yes], no_ask[buy_no]]
    if len(real) < 30:
        return {"n": int(len(real)), "insufficient": True}
    ci = E.cluster_bootstrap(real, clus)
    by_price = []
    for a, b in ((0, .1), (.1, .3), (.3, .7), (.7, .9), (.9, 1.01)):
        m = (price >= a) & (price < b)
        if m.sum() >= 20:
            by_price.append({"price": f"{a:.1f}-{min(b, 1):.1f}", "n": int(m.sum()),
                             "predicted": float(pred[m].mean()), "realized": float(real[m].mean())})
    return {"n": int(len(real)), "event_hours": int(len(np.unique(clus))), "predicted_edge": float(pred.mean()),
            "realized_edge_ci": ci, "realized_over_predicted": float(ci["point"] / pred.mean()) if pred.mean() else None,
            "share_yes": float(buy_yes.sum() / len(real)), "by_entry_price": by_price}


def implied_sigma_per_event(Q: dict, ln_fn) -> dict:
    """Invert each (event, decision) quote ladder for the σ that best fits the mids (least squares in prob space).
    ln_fn(s0, sigma, T) → (mu, sl). Returns {(event, decision_ts): sigma}."""
    from scipy.optimize import minimize_scalar

    from .panel import prob_yes
    out = {}
    keys = np.char.add(Q["event"].astype(str), np.char.add("|", Q["decision_ts"].astype(str)))
    for k in np.unique(keys):
        m = keys == k
        if m.sum() < 3:
            continue
        s0, T = float(Q["s0"][m][0]), float(Q["mins_to_close"][m][0] * 60)
        w = np.clip(1 - 2 * np.abs(Q["mid"][m] - 0.5), 0.05, 1)          # weight near-the-money quotes

        def loss(ls):
            mu, sl = ln_fn(np.array([s0]), np.array([np.exp(ls)]), np.array([T]))
            p = prob_yes(np.repeat(mu, m.sum()), np.repeat(sl, m.sum()), Q["strike_type"][m], Q["floor"][m], Q["cap"][m])
            return float(np.sum(w * (p - Q["mid"][m]) ** 2))
        r = minimize_scalar(loss, bounds=(np.log(1e-6), np.log(2e-3)), method="bounded", options={"xatol": 1e-3})
        out[k] = float(np.exp(r.x))
    return out
