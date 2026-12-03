"""P3 runner — walk-forward volatility forecaster evaluation on official CF index data.

  backend/.venv/bin/python scripts/research_vol.py [--assets BTC,ETH] [--no-lockbox]

Selection happens on validation folds only; test folds are pooled for the report; the lockbox is evaluated only
when explicitly requested (default: NOT evaluated).
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.config import BENCHMARK_INDEX, Asset, get_settings  # noqa: E402
from kqt.research import evaluation as E  # noqa: E402
from kqt.research import vol as V  # noqa: E402
from kqt.research.registry import Registry  # noqa: E402
from kqt.storage.db import init_db, make_engine  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--assets", default="BTC,ETH,SOL,XRP,HYPE")
ap.add_argument("--lockbox", action="store_true", help="evaluate the frozen choice on the lockbox (once)")
args = ap.parse_args()

R = ROOT / "data" / "parquet" / "research"
eng = make_engine(get_settings().database_url)
init_db(eng)
reg = Registry(eng)
reg.freeze_criteria()
crit = reg.criteria()
wfc = crit["walk_forward"]


def load(idx: str) -> V.Series:
    import duckdb
    rows = duckdb.connect().execute(
        f"SELECT minute_ts, close, rv_1s FROM read_parquet('{R}/cf_minutes/*/*{idx}*.parquet', union_by_name=true) ORDER BY minute_ts").fetchall()
    a = np.array(rows, dtype=float)
    return V.to_grid(a[:, 0].astype(np.int64), a[:, 1], a[:, 2])


def candidates(s, idx, hz, train_end_i):
    out = {
        "realized_60m": V.f_rv_k(s, idx, 1, 60),           # frozen baseline
        "rv1s_60m": V.f_rv1s(s, idx, 60),
        "rv1m_240m": V.f_rv_k(s, idx, 1, 240),
        "rv5m_24h": V.f_rv_k(s, idx, 5, 1440),
        "rv15m_24h": V.f_rv_k(s, idx, 15, 1440),
    }
    for lam in (0.94, 0.97, 0.99, 0.995):
        out[f"ewma1m_{lam}"] = V.f_ewma(s, idx, lam, 1)
    for lam in (0.9, 0.97, 0.99):
        out[f"ewma5m_{lam}"] = V.f_ewma(s, idx, lam, 5)
    g, params = V.f_garch_path(s, idx, hz, train_end_i, k=5)
    out["garch5m_path"] = g
    return out, params


def run_asset(asset: str) -> dict:
    idx_id = BENCHMARK_INDEX[Asset(asset)]
    s = load(idx_id)
    di, hz = V.decision_points(s)
    y = V.targets(s, di, hz)
    ts = s.minute_ts[di]
    wf = E.walk_forward(int(s.minute_ts[0]), int(s.minute_ts[-1]), wfc["train_days"], wfc["validate_days"],
                        wfc["test_days"], wfc["step_days"], wfc["embargo_hours"], wfc["lockbox_days"])
    per_fold, test_rows = [], {}
    for f in wf["folds"]:
        tr = (ts >= f.train[0]) & (ts < f.train[1])
        va = (ts >= f.validate[0]) & (ts < f.validate[1])
        te = (ts >= f.test[0]) & (ts < f.test[1])
        train_end_i = int(np.searchsorted(s.minute_ts, f.train[1]))
        cands, gp = candidates(s, di, hz, train_end_i)
        X = V.har_features(s, di)
        ok = np.all(np.isfinite(X), 1) & (X.min(1) > 0)
        pred, beta = V.fit_har(X[tr & ok], y[tr & ok])
        har = np.full(len(di), np.nan)
        har[ok] = pred(X[ok])
        cands["har_1h_6h_24h"] = har
        how = V.hour_of_week(ts)
        for name in list(cands):                        # seasonal variants, factor fitted on TRAIN only
            fac = V.fit_seasonal(how[tr], y[tr], cands[name][tr])
            cands[f"{name}+season"] = cands[name] * fac[how]
        # family selection on VALIDATION (e.g. which λ), recorded; everything is logged
        val_scores = {n: V.score(y[va], f_[va])["qlike"] for n, f_ in cands.items()}
        for n, f_ in cands.items():
            reg.log_experiment(f"vol:{asset}:{n}", "P3", "validate", {"fold": f.k, "candidate": n},
                               f"cf_minutes:{idx_id}", {"val_qlike": val_scores[n]})
        best = min(val_scores, key=val_scores.get)
        per_fold.append({"fold": f.k, "selected_on_validation": best, "garch_params": gp,
                         "har_beta": [float(b) for b in beta]})
        for n, f_ in cands.items():
            test_rows.setdefault(n, []).append((y[te], f_[te], hz[te], ts[te]))
    report = {"asset": asset, "folds": len(wf["folds"]), "per_fold": per_fold, "candidates": {}}
    base = np.concatenate([np.c_[a, b] for a, b, _, _ in test_rows["realized_60m"]])
    for n, parts in test_rows.items():
        yy = np.concatenate([p[0] for p in parts])
        ff = np.concatenate([p[1] for p in parts])
        hh = np.concatenate([p[2] for p in parts])
        ok = np.isfinite(ff) & np.isfinite(base[:, 1])
        sc = V.score(yy[ok], ff[ok])
        dm = E.diebold_mariano(V.qlike_rows(yy[ok], ff[ok]), V.qlike_rows(base[ok, 0], base[ok, 1]))
        by_h = {int(h): V.score(yy[ok & (hh == h)], ff[ok & (hh == h)])["bias_ratio"] for h in (5, 15, 30, 60)}
        regime = np.digitize(base[:, 1], np.nanquantile(base[:, 1], [1 / 3, 2 / 3]))
        by_reg = {r: V.score(yy[ok & (regime == i)], ff[ok & (regime == i)])["bias_ratio"]
                  for i, r in enumerate(("low", "mid", "high"))}
        report["candidates"][n] = {**sc, "dm_vs_baseline": dm, "bias_by_horizon": by_h, "bias_by_regime": by_reg}
    ranked = sorted(report["candidates"].items(), key=lambda kv: kv[1]["qlike"])
    report["ranking_test_qlike"] = [k for k, _ in ranked[:10]]
    lo, hi = crit["volatility"]["bias_ratio_range"]
    acc = {}
    for n, c in report["candidates"].items():
        regimes_ok = all(v is not None and lo <= v <= hi for v in c["bias_by_regime"].values())
        acc[n] = bool(c["dm_vs_baseline"]["stat"] < 0 and c["dm_vs_baseline"]["p_value"] < crit["volatility"]["dm_alpha"]
                      and regimes_ok)
    report["accepted"] = [n for n, ok_ in acc.items() if ok_]
    return report


out = {"generated_ts": time.time(), "lockbox_evaluated": False, "assets": {}}
for a in args.assets.split(","):
    t0 = time.time()
    out["assets"][a] = run_asset(a)
    r = out["assets"][a]
    print(f"{a}: {r['folds']} folds, best test QLIKE: {r['ranking_test_qlike'][:3]}; accepted: {r['accepted'][:6]} "
          f"({time.time() - t0:.0f}s)", flush=True)
rep_dir = R / "reports"
rep_dir.mkdir(parents=True, exist_ok=True)
path = rep_dir / f"P3_vol_{time.strftime('%Y%m%d_%H%M')}.json"
path.write_text(json.dumps(out, default=str, indent=1))
print("report:", path)
