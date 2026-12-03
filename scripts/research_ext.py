"""Stage 2 research extension runner.

  backend/.venv/bin/python scripts/research_ext.py diag     # X0: failure diagnosis on DEVELOPMENT data only

Development data = pre-lockbox Tier Q panels written by `research_stage2.py --dump-dev-panel`
(data/parquet/research/panels/Q_<ASSET>_dev.parquet). This phase never reads lockbox quotes: every row is asserted to
be before the lockbox start recorded in the latest Stage 2 report. Results are DESCRIPTIVE (data already seen in
Stage 2); they generate hypotheses and claim nothing.
"""
import argparse
import glob
import json
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.research import evaluation as E  # noqa: E402
from kqt.research.panel import taker_fee_per_contract  # noqa: E402

R = ROOT / "data" / "parquet" / "research"
ASSETS = ("BTC", "ETH", "SOL", "XRP", "HYPE")
MIN_EDGE = 0.02                         # Stage 2 selection rule (== BTConfig.min_net_edge)
EPS = 1e-3


def load_dev(asset: str, lock0: int) -> dict | None:
    f = R / "panels" / f"Q_{asset}_dev.parquet"
    if not f.exists():
        return None
    t = pq.read_table(f).to_pydict()
    Q = {k: np.asarray(v) for k, v in t.items()}
    assert (Q["decision_ts"] < lock0).all(), f"{asset}: development panel contains lockbox rows — refusing"
    ok = np.isfinite(Q["bid"]) & np.isfinite(Q["ask"]) & np.isfinite(Q["p_model"]) & (Q["ask"] > Q["bid"] - 1e-9)
    return {k: v[ok] for k, v in Q.items()}


def ci(v, cl, B=2000):
    if len(v) < 30 or len(np.unique(cl)) < 10:
        return {"n": int(len(v)), "insufficient": True}
    c = E.cluster_bootstrap(np.asarray(v, float), np.asarray(cl), B=B)
    c["n"] = int(len(v))
    return c


def ll(p, y):
    p = np.clip(p, EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def slope_ci(x, z, cl, B=1000, seed=0):
    """OLS slope of z on x (through the origin) with an event-cluster bootstrap CI."""
    def fit(xx, zz):
        d = float(xx @ xx)
        return float(xx @ zz / d) if d > 0 else np.nan
    point = fit(x, z)
    u, inv = np.unique(cl, return_inverse=True)
    order = np.argsort(inv, kind="stable")
    starts = np.r_[0, np.cumsum(np.bincount(inv))]
    idx = [order[starts[i]:starts[i + 1]] for i in range(len(u))]
    rng = np.random.default_rng(seed)
    bs = []
    for _ in range(B):
        pick = np.concatenate([idx[i] for i in rng.integers(0, len(u), len(u))])
        bs.append(fit(x[pick], z[pick]))
    lo, hi = np.nanquantile(bs, [0.025, 0.975])
    return {"point": point, "lo": float(lo), "hi": float(hi), "n_clusters": int(len(u))}


def calib_slope(p, y):
    pc = np.clip(p, EPS, 1 - EPS)
    s = E.calibration_slope(pc, y)
    return {"slope": s.get("slope"), "slope_se": s.get("slope_se"), "ece": E.reliability(pc, y)["ece"]}


def bucketed(values, key, edges, cl, labels=None):
    out = []
    for i, (a, b) in enumerate(zip(edges[:-1], edges[1:])):
        m = (key >= a) & (key < b)
        if m.sum() >= 30:
            r = ci(values[m], cl[m])
            r["bucket"] = labels[i] if labels else f"{a:g}–{b:g}"
            out.append(r)
    return out


def selections(Q):
    """Exactly cheap_vs_underpriced.selection_test's rule, but returning the per-row arrays."""
    p, y, bid, ask = Q["p_model"], Q["y"].astype(float), Q["bid"], Q["ask"]
    cost_yes = ask + taker_fee_per_contract(ask, 100)
    no_ask = 1 - bid
    cost_no = no_ask + taker_fee_per_contract(no_ask, 100)
    buy_yes = (p - cost_yes) >= MIN_EDGE
    buy_no = (((1 - p) - cost_no) >= MIN_EDGE) & ~buy_yes
    cat = lambda a, b: np.r_[a[buy_yes], b[buy_no]]           # noqa: E731
    return {"pred": cat(p - cost_yes, (1 - p) - cost_no), "real": cat(y - cost_yes, (1 - y) - cost_no),
            "price": cat(ask, no_ask), "p_side": cat(p, 1 - p), "won": cat(y, 1 - y),
            "tau": cat(Q["mins_to_close"], Q["mins_to_close"]), "spread": cat(ask - bid, ask - bid),
            "cl": cat(Q["cluster"], Q["cluster"]), "n_rows": int(len(p))}


def diag_asset(Q):
    y = Q["y"].astype(float)
    cl = Q["cluster"]
    out = {"rows": int(len(y)), "event_hours": int(len(np.unique(cl))),
           "quote_days": round(float((Q["decision_ts"].max() - Q["decision_ts"].min()) / 86_400_000), 1)}
    # A. model vs market on every row (Δ>0 ⇒ model better than the mid)
    out["A_logloss_market_minus_model"] = ci(ll(Q["mid"], y) - ll(Q["p_model"], y), cl)
    liquid = (Q["ask"] - Q["bid"]) <= 0.04
    out["A_liquid_only"] = ci(ll(Q["mid"][liquid], y[liquid]) - ll(Q["p_model"][liquid], y[liquid]), cl[liquid])
    # B. does model–market disagreement predict the outcome residual? β≈1: trust model; β≈0: no info beyond price
    d = Q["p_model"] - Q["mid"]
    out["B_disagreement_sd"] = float(np.std(d))
    out["B_abs_disagreement_q"] = {str(q): float(np.quantile(np.abs(d), q)) for q in (0.5, 0.9, 0.99)}
    out["B_beta_resid_on_disagreement"] = slope_ci(d, y - Q["mid"], cl)
    out["B_beta_liquid_only"] = slope_ci(d[liquid], (y - Q["mid"])[liquid], cl[liquid])
    age = (Q["decision_ts"] - Q["quote_ts"]) / 1000.0
    out["B_quote_age_s_q"] = {str(q): float(np.quantile(age, q)) for q in (0.5, 0.9, 0.99)}
    fresh = liquid & (age <= 60)
    out["B_beta_liquid_fresh60s"] = slope_ci(d[fresh], (y - Q["mid"])[fresh], cl[fresh]) if fresh.sum() > 500 else {"insufficient": True}
    out["A_liquid_fresh60s"] = ci(ll(Q["mid"][fresh], y[fresh]) - ll(Q["p_model"][fresh], y[fresh]), cl[fresh])
    # C. winner's curse decomposition (Stage 2 rule)
    S = selections(Q)
    out["C_selected"] = {"n": int(len(S["real"])), "share_of_rows": round(len(S["real"]) / max(1, S["n_rows"]), 4),
                         "predicted_mean": float(S["pred"].mean()) if len(S["pred"]) else None,
                         "realized": ci(S["real"], S["cl"])}
    if len(S["real"]) >= 30:
        out["C_calibration_selected"] = calib_slope(S["p_side"], S["won"])
        out["C_by_entry_price"] = bucketed(S["real"], S["price"], [0, .1, .3, .5, .7, .9, 1.01], S["cl"])
        out["C_by_tau_min"] = bucketed(S["real"], S["tau"], [0, 10, 20, 45, 61], S["cl"], ["5", "15", "30", "60"])
        out["C_by_predicted_edge"] = bucketed(S["real"], S["pred"], [.02, .05, .10, .20, 1.01], S["cl"],
                                              ["2–5¢", "5–10¢", "10–20¢", "≥20¢"])
        out["C_by_spread"] = bucketed(S["real"], S["spread"], [0, .015, .035, .065, 1.01], S["cl"],
                                      ["1¢", "2–3¢", "4–6¢", "≥7¢"])
    out["E_calibration_all"] = {"model": calib_slope(Q["p_model"], y), "market_mid": calib_slope(Q["mid"], y)}
    return out, S


def favourite_longshot(Qs):
    """D. Model-free: net edge of buying each side at its executable ask (after fees), by ask bucket, pooled."""
    out = {"note": "two-sided quotes only (bid > 0, ask < 1, spread ≤ cap), both sides bought at the ask incl. taker "
                   "fee; placeholder quotes in one-sided books are NOT executable and are excluded; rows within an "
                   "event-hour are dependent → event-cluster bootstrap"}
    for cap in (0.02, 0.04):
        out[f"pooled_by_ask_spread_le_{int(cap * 100)}c"] = _fl(Qs, cap)
    return out


def _fl(Qs, cap):
    vals, price, cl = [], [], []
    for a, Q in Qs.items():
        two = (Q["bid"] > 0) & (Q["ask"] < 1) & ((Q["ask"] - Q["bid"]) <= cap + 1e-9)
        Q = {k: v[two] for k, v in Q.items()}
        y = Q["y"].astype(float)
        tag = np.char.add(a + ":", Q["cluster"].astype(str))
        ok = (Q["ask"] < 1) & (Q["ask"] > 0)
        c_yes = Q["ask"] + taker_fee_per_contract(Q["ask"], 100)
        vals.append((y - c_yes)[ok]); price.append(Q["ask"][ok]); cl.append(tag[ok])
        no_ask = 1 - Q["bid"]
        ok2 = (no_ask < 1) & (no_ask > 0)
        c_no = no_ask + taker_fee_per_contract(no_ask, 100)
        vals.append(((1 - y) - c_no)[ok2]); price.append(no_ask[ok2]); cl.append(tag[ok2])
    v, p, c = np.concatenate(vals), np.concatenate(price), np.concatenate(cl)
    edges = [0.01, .03, .07, .15, .30, .50, .70, .85, .93, .97, 1.0]
    return bucketed(v, p, edges, c)


def run_diag():
    rep_path = sorted(glob.glob(str(R / "reports" / "stage2_*.json")))[-1]
    rep = json.loads(Path(rep_path).read_text())
    lock0 = min(int(x["lockbox"][0]) for x in rep["assets"].values() if x.get("lockbox"))
    out = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "data_role": "development (pre-lockbox)",
           "lockbox_start_ms": lock0, "source_report": Path(rep_path).name, "assets": {}}
    Qs, Ss = {}, {}
    for a in ASSETS:
        Q = load_dev(a, lock0)
        if Q is None:
            out["assets"][a] = {"missing": True}
            continue
        Qs[a] = Q
        out["assets"][a], Ss[a] = diag_asset(Q)
        print(f"{a}: rows {len(Q['y'])}, selected {out['assets'][a]['C_selected']['n']}", flush=True)
    out["D_favourite_longshot"] = favourite_longshot(Qs)
    cat = lambda k: np.concatenate([Ss[a][k] for a in Ss])   # noqa: E731
    pcl = np.concatenate([np.char.add(a + ":", Ss[a]["cl"].astype(str)) for a in Ss])
    out["C_pooled_by_entry_price"] = bucketed(cat("real"), cat("price"), [0, .1, .3, .5, .7, .9, 1.01], pcl)
    out["C_pooled_by_predicted_edge"] = bucketed(cat("real"), cat("pred"), [.02, .05, .10, .20, 1.01], pcl,
                                                 ["2–5¢", "5–10¢", "10–20¢", "≥20¢"])
    dst = R / "reports" / f"stage2x_diag_{time.strftime('%Y%m%d_%H%M')}.json"
    dst.write_text(json.dumps(out, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    print("wrote", dst)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["diag"])
    a = ap.parse_args()
    if a.phase == "diag":
        run_diag()
