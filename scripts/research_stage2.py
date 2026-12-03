"""Stage 2 research runner (P3 → P8) on the compact backfill. Read-only with respect to live data.

  backend/.venv/bin/python scripts/research_stage2.py [--assets BTC,ETH,SOL,XRP,HYPE]

Writes data/parquet/research/reports/stage2_<ts>.json (small) and logs every variant to the registry.
The 30-day lockbox is NOT evaluated here.
"""
import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import warnings

import numpy as np

warnings.filterwarnings("ignore", category=RuntimeWarning)   # empty-slice warnings for candidates lacking history

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.config import BENCHMARK_INDEX, Asset, get_settings  # noqa: E402
from kqt.research import cheap_vs_underpriced as C  # noqa: E402
from kqt.research import evaluation as E  # noqa: E402
from kqt.research import panel as PN  # noqa: E402
from kqt.research import signals as SG  # noqa: E402
from kqt.research import vol as V  # noqa: E402
from kqt.research.backtest import BTConfig, run_tier_q, summarize  # noqa: E402
from kqt.research.portfolio import select_event  # noqa: E402
from kqt.research.registry import Registry, evaluate_acceptance, migrate_from_live, research_engine  # noqa: E402
from kqt.storage.db import init_db, make_engine  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--assets", default="BTC,ETH,SOL,XRP,HYPE")
ap.add_argument("--dump-dev-panel", action="store_true",
                help="write each asset's PRE-LOCKBOX Tier Q panel to research/panels/ (development data only)")
args = ap.parse_args()
R = ROOT / "data" / "parquet" / "research"
eng = make_engine(get_settings().database_url)
init_db(eng)
reng = research_engine()
reg = Registry(reng)                       # registry lives in data/research.db (never locks the live DB)
migrate_from_live(reng, eng)
reg.freeze_criteria()
crit = reg.criteria()
WF = crit["walk_forward"]
A11_BASELINE = "ewma1m_0.97"
t_start = time.time()


def log(msg):
    print(f"[{time.time() - t_start:6.0f}s] {msg}", flush=True)


def load_grid(idx):
    import duckdb
    a = np.array(duckdb.connect().execute(
        f"SELECT minute_ts, close, rv_1s FROM read_parquet('{R}/cf_minutes/*/*{idx}*.parquet', union_by_name=true) ORDER BY 1").fetchall(), float)
    return V.to_grid(a[:, 0].astype(np.int64), a[:, 1], a[:, 2])


def vol_candidates_static(s, di):
    out = {"realized_60m": V.f_rv_k(s, di, 1, 60), "rv1s_60m": V.f_rv1s(s, di, 60), "rv1m_240m": V.f_rv_k(s, di, 1, 240),
           "rv5m_24h": V.f_rv_k(s, di, 5, 1440), "rv15m_24h": V.f_rv_k(s, di, 15, 1440)}
    for lam in (0.94, 0.97, 0.99, 0.995):
        out[f"ewma1m_{lam}"] = V.f_ewma(s, di, lam, 1)
    for lam in (0.9, 0.97, 0.99):
        out[f"ewma5m_{lam}"] = V.f_ewma(s, di, lam, 5)
    return out


def fold_candidates(s, di, hz, y, tr_mask, train_end_i, static):
    c = dict(static)
    try:
        c["garch5m_path"], _ = V.f_garch_path(s, di, hz, train_end_i, k=5)
    except Exception as e:  # noqa: BLE001
        log(f"garch failed: {e!r}")
    X = V.har_features(s, di)
    ok = np.all(np.isfinite(X), 1) & (X.min(1) > 0)
    pred, _ = V.fit_har(X[tr_mask & ok], y[tr_mask & ok])
    har = np.full(len(di), np.nan)
    har[ok] = pred(X[ok])
    c["har_1h_6h_24h"] = har
    how = V.hour_of_week(s.minute_ts[di])
    for n in list(c):
        fac = V.fit_seasonal(how[tr_mask], y[tr_mask], c[n][tr_mask])
        c[f"{n}+season"] = c[n] * fac[how]
    return c


def run_asset(asset):
    idx = BENCHMARK_INDEX[Asset(asset)]
    s = load_grid(idx)
    di, hz = V.decision_points(s)
    yv = V.targets(s, di, hz)
    dec_ts = s.minute_ts[di] + 60_000                          # decision time = close of the decision bar
    wf = E.walk_forward(int(dec_ts[0]), int(dec_ts[-1]), WF["train_days"], WF["validate_days"], WF["test_days"],
                        WF["step_days"], WF["embargo_hours"], WF["lockbox_days"])
    folds = wf["folds"]
    static = vol_candidates_static(s, di)
    sigma_by_fold, vol_rows, chosen = {}, {}, []
    for f in folds:
        tr = (dec_ts >= f.train[0]) & (dec_ts < f.train[1])
        va = (dec_ts >= f.validate[0]) & (dec_ts < f.validate[1])
        te = (dec_ts >= f.test[0]) & (dec_ts < f.test[1])
        cands = fold_candidates(s, di, hz, yv, tr, int(np.searchsorted(s.minute_ts, f.train[1])), static)
        vq = {n: V.score(yv[va], c[va])["qlike"] for n, c in cands.items()}
        for n in cands:
            reg.log_experiment(f"vol:{asset}:{n}", "P3", "validate", {"fold": f.k}, f"cf:{idx}", {"val_qlike": vq[n]})
        best = min(vq, key=vq.get)
        chosen.append(best)
        sigma_by_fold[f.k] = (best, cands[best], cands[A11_BASELINE])
        for n, c in cands.items():
            vol_rows.setdefault(n, []).append((yv[te], c[te], hz[te]))
    # ---- P3 pooled test scores
    base = np.concatenate([np.c_[a, b] for a, b, _ in vol_rows["realized_60m"]])
    vol_report = {}
    for n, parts in vol_rows.items():
        yy, ff = np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])
        ok = np.isfinite(ff) & np.isfinite(base[:, 1])
        if ok.sum() < 100:
            continue
        sc = V.score(yy[ok], ff[ok])
        dm = E.diebold_mariano(V.qlike_rows(yy[ok], ff[ok]), V.qlike_rows(base[ok, 0], base[ok, 1]))
        reg_ = np.digitize(base[ok, 1], np.nanquantile(base[ok, 1], [1 / 3, 2 / 3]))
        by_reg = {r: V.score(yy[ok][reg_ == i], ff[ok][reg_ == i])["bias_ratio"] for i, r in enumerate(("low", "mid", "high"))}
        lo, hi = crit["volatility"]["bias_ratio_range"]
        vol_report[n] = {**sc, "dm_vs_realized_60m": dm, "bias_by_regime": by_reg,
                         "accepted": bool(dm["stat"] < 0 and dm["p_value"] < crit["volatility"]["dm_alpha"]
                                          and all(v is not None and lo <= v <= hi for v in by_reg.values()))}
    sel_names = {}
    for c in chosen:
        sel_names[c] = sel_names.get(c, 0) + 1
    log(f"{asset}: P3 {len(folds)} folds, chosen on validation: {sel_names}")

    def sigma_lookup(which):
        fmap = {}
        for f in folds:
            name, arr, a11 = sigma_by_fold[f.k]
            src = arr if which == "chosen" else a11
            m = (dec_ts >= f.train[0]) & (dec_ts < f.test[1])
            for t, v in zip(dec_ts[m], src[m]):
                fmap.setdefault(f.k, {})[int(t)] = v
        return fmap

    sig_chosen, sig_a11 = sigma_lookup("chosen"), sigma_lookup("a11")

    def vol_fn_for(fmap, k):
        mk = fmap.get(k, {})                    # folds without data (e.g. download gaps) contribute no rows

        def fn(_asset, ts):
            out = np.full(len(ts), np.nan)
            for i, t in enumerate(ts):
                v = mk.get(int(t))
                if v is not None and np.isfinite(v) and v > 0:
                    out[i] = math.sqrt(v / 60)
            return out
        return fn

    # ---- P4 outcome panel per fold (test rows) + momentum (P7) over the model
    test_rows, mom_d, mom_cl, cal_tr = {"chosen": [], "a11": []}, [], [], []
    for f in folds:
        for which, fmap in (("chosen", sig_chosen), ("a11", sig_a11)):
            P = PN.build_outcome_panel(R, asset, vol_fn_for(fmap, f.k))
            te = (P["decision_ts"] >= f.test[0]) & (P["decision_ts"] < f.test[1])
            test_rows[which].append({k: v[te] for k, v in P.items()})
            if which == "chosen":
                tr = (P["decision_ts"] >= f.train[0]) & (P["decision_ts"] < f.train[1])
                mom = SG.momentum_features(P, s.minute_ts, s.close, P["sigma_s"] * math.sqrt(60))
                F = np.column_stack([np.nan_to_num(v) for v in mom.values()])
                base_x = C.logit(P["p_model"])
                Xb = np.column_stack([np.ones_like(base_x), base_x])
                mu_, sd_ = F[tr].mean(0), F[tr].std(0) + 1e-12
                Xe = np.column_stack([Xb, np.clip((F - mu_) / sd_, -5, 5)])
                if tr.sum() > 1000 and te.sum() > 100:
                    bb, be = SG._fit_logit(Xb[tr], P["y"][tr].astype(float)), SG._fit_logit(Xe[tr], P["y"][tr].astype(float))
                    pb, pe = 1 / (1 + np.exp(-Xb[te] @ bb)), 1 / (1 + np.exp(-Xe[te] @ be))
                    mom_d.append(E.row_log_loss(pb, P["y"][te]) - E.row_log_loss(pe, P["y"][te]))
                    mom_cl.append(P["cluster"][te])
    out_cal = {}
    pooled = {w: {k: np.concatenate([r[k] for r in rows]) for k in rows[0]} for w, rows in test_rows.items() if rows}
    for w, Pp in pooled.items():
        p, y = Pp["p_model"], Pp["y"].astype(float)
        cs = E.calibration_slope(p, y)
        out_cal[w] = {"rows": int(len(y)), "event_hours": int(len(np.unique(Pp["cluster"]))),
                      "oos_days": round((Pp["decision_ts"].max() - Pp["decision_ts"].min()) / 86_400_000, 1) if len(y) else 0,
                      "brier": E.brier(p, y), "logloss": E.log_loss(p, y), "ece": E.reliability(p, y)["ece"],
                      "slope": cs, "reliability": E.reliability(p, y)["table"]}
    if "chosen" in pooled and "a11" in pooled and len(pooled["chosen"]["y"]) == len(pooled["a11"]["y"]):
        d = E.row_log_loss(pooled["a11"]["p_model"], pooled["a11"]["y"]) - E.row_log_loss(pooled["chosen"]["p_model"], pooled["chosen"]["y"])
        out_cal["chosen_vs_a11_logloss_improvement_ci"] = E.cluster_bootstrap(d, pooled["chosen"]["cluster"])
    mom_res = ({"delta_logloss_ci": E.cluster_bootstrap(np.concatenate(mom_d), np.concatenate(mom_cl)), "folds": len(mom_d)}
               if mom_d else {"insufficient": True})
    log(f"{asset}: P4 outcome panel OOS rows {out_cal.get('chosen', {}).get('rows')}, "
        f"logloss chosen {out_cal.get('chosen', {}).get('logloss')}, a11 {out_cal.get('a11', {}).get('logloss')}")

    # ---- Tier Q (EXPLORATORY: quotes only after Kalshi's cutoff; pre-lockbox days only)
    lock0 = wf["lockbox"][0]
    last = folds[-1].k if folds else None
    tierq = {"label": "EXPLORATORY — not eligible for validation (quote history shorter than frozen walk-forward)"}
    if last is not None:
        P_all = PN.build_outcome_panel(R, asset, vol_fn_for(sig_chosen, last))
        try:
            Q = PN.attach_quotes(R, P_all)
        except Exception as e:  # noqa: BLE001
            Q = {"y": np.array([])}
            tierq["error"] = repr(e)
        pre = Q["decision_ts"] < lock0 if len(Q["y"]) else np.array([], bool)
        Q = {k: v[pre] for k, v in Q.items()} if len(Q["y"]) else Q
        tierq["rows"] = int(len(Q["y"]))
        if args.dump_dev_panel and len(Q["y"]):
            import pyarrow as pa
            import pyarrow.parquet as pq
            assert (Q["decision_ts"] < lock0).all(), "dev panel must not contain lockbox rows"
            pdir = R / "panels"
            pdir.mkdir(parents=True, exist_ok=True)
            cols = {k: (v.astype(str) if v.dtype == object else v) for k, v in Q.items() if np.ndim(v) == 1}
            pq.write_table(pa.table(cols), pdir / f"Q_{asset}_dev.parquet", compression="zstd")
            tierq["dev_panel"] = f"panels/Q_{asset}_dev.parquet"
        if len(Q["y"]) > 2000:
            tierq["quote_days"] = round((Q["decision_ts"].max() - Q["decision_ts"].min()) / 86_400_000, 1)
            tierq["market_calibration"] = C.market_calibration(Q["mid"], Q["y"])
            sf = E.walk_forward(int(Q["decision_ts"].min()), int(Q["decision_ts"].max()), 14, 3, 7, 7, 1, 0)["folds"]
            tierq["exploratory_folds"] = len(sf)
            tierq["incremental_information"] = C.incremental_information(Q, sf, B=400)
            tierq["selection_raw_model"] = C.selection_test(Q, "p_model")
            # stacked probability (fold-trained) for selection + backtests
            p_stack = np.full(len(Q["y"]), np.nan)
            for f in sf:
                tr = (Q["decision_ts"] >= f.train[0]) & (Q["decision_ts"] < f.train[1])
                te = (Q["decision_ts"] >= f.test[0]) & (Q["decision_ts"] < f.test[1])
                if tr.sum() > 500 and te.sum():
                    p_stack[te] = C.stack_predict(C.fit_stack(Q["mid"][tr], Q["p_model"][tr], Q["y"][tr]), Q["mid"][te], Q["p_model"][te])
            Q["p_stack"] = p_stack
            inT = np.isfinite(p_stack)
            QT = {k: v[inT] for k, v in Q.items()}
            tierq["selection_stacked"] = C.selection_test(QT, "p_stack") if inT.sum() > 100 else {"insufficient": True}
            import duckdb
            cnd = duckdb.connect().execute(f"SELECT ticker, end_ts, yes_ask, yes_bid, volume FROM read_parquet('{R}/candles/*/*.parquet', union_by_name=true) "
                                           "WHERE yes_ask IS NOT NULL ORDER BY ticker, end_ts").fetchnumpy()
            nq_idx = {}
            tk = cnd["ticker"]
            bnd = np.r_[0, np.nonzero(tk[1:] != tk[:-1])[0] + 1, len(tk)]
            for a, b in zip(bnd[:-1], bnd[1:]):
                nq_idx[tk[a]] = (cnd["end_ts"][a:b].astype(np.int64), cnd["yes_ask"][a:b], cnd["yes_bid"][a:b], cnd["volume"][a:b])

            def next_quote(ticker, ts):
                q = nq_idx.get(ticker)
                if q is None:
                    return None
                j = np.searchsorted(q[0], ts, side="right")
                if j >= len(q[0]) or q[0][j] - ts > 120_000 or q[2][j] is None or not np.isfinite(q[2][j]):
                    return None
                return float(q[1][j]), float(q[2][j]), float(q[3][j] or 0), int(q[0][j])

            def selector(cands):
                by_ev = {}
                for c in cands:
                    by_ev.setdefault(c[1]["event"], []).append(c)
                keep = []
                rng = np.random.default_rng(0)
                for ev, cs in by_ev.items():
                    i0 = cs[0][0]
                    s0, sg, T = QT["s0"][i0], QT["sigma_s"][i0], QT["mins_to_close"][i0] * 60.0
                    samples = []
                    for mult in (1.0, 0.7, 1.3):
                        mu, sl = PN.ln_params_no_obs(np.array([s0]), np.array([sg * mult]), np.array([T]))
                        samples.append(np.exp(rng.normal(mu[0], sl[0], 4000)) / 60)
                    con = [{"strike_type": c[1]["strike_type"], "floor": c[1]["floor"], "cap": c[1]["cap"], "side": c[2].side,
                            "cost": float(c[2].capital_required) / max(1, int(float(c[2].qty))), "qty": int(float(c[2].qty))}
                           for c in cs]
                    keep += [cs[j] for j in select_event(con, *samples)]
                return keep

            bts = {}
            for name, col, sel in (("S_raw_model", "p_model", None), ("S_stacked", "p_stack", None),
                                   ("S_stacked_event_selector", "p_stack", selector)):
                # raw model needs no fold training → all pre-lockbox quotes; stacked variants only where p_stack exists
                data = Q if col == "p_model" else QT
                res = run_tier_q(data, next_quote, asset, p_col=col, cfg=BTConfig(uncertainty=0.02), selector=sel)
                summ = summarize(res, folds=sf)
                bts[name] = summ
                reg.log_experiment(f"strategy:{asset}:{name}", "A-2.0-exploratory", "test",
                                   {"p_col": col, "selector": bool(sel), "tier": "Q"}, f"tierq:{asset}", summ)
                bts[name]["_pnl_by_cluster"] = res.pnl_by_cluster()
            tierq["backtests"] = bts
            tierq["cross_strike"] = SG.cross_strike_verticals(Q, next_quote, PN.taker_fee_per_contract)   # model-free
    log(f"{asset}: Tier Q rows {tierq.get('rows')}, folds {tierq.get('exploratory_folds')}")
    return {"vol": vol_report, "vol_chosen_counts": sel_names, "outcome_calibration": out_cal,
            "momentum_over_model": mom_res, "tier_q": tierq, "folds": len(folds),
            "lockbox": [int(x) for x in wf["lockbox"]]}


report = {"generated": datetime.now(__import__("datetime").timezone.utc).isoformat(), "criteria_sha": reg.freeze_criteria(), "assets": {}}


def data_quality_gate():
    """A1: recompute every settlement from backfilled official CF seconds; compare with Kalshi expiration values."""
    import duckdb
    q = f"""
    WITH s AS (SELECT index_id, close_ts, avg(value) avg60, count(*) n
               FROM read_parquet('{R}/cf_settle/*/*.parquet', union_by_name=true) GROUP BY 1,2),
    m AS (SELECT DISTINCT asset, event_ticker, close_ts, expiration_value
          FROM read_parquet('{R}/markets/*/*.parquet', union_by_name=true) WHERE expiration_value IS NOT NULL),
    idx AS (SELECT * FROM (VALUES ('BTC','BRTI'),('ETH','ETHUSD_RTI'),('SOL','SOLUSD_RTI'),('XRP','XRPUSD_RTI'),
                                  ('HYPE','HYPEUSD_RTI')) t(asset, index_id))
    SELECT m.asset, count(DISTINCT m.close_ts) n_hours,
      count(DISTINCT CASE WHEN s.n = 60 THEN m.close_ts END) complete,
      count(DISTINCT CASE WHEN s.n = 60 AND abs(s.avg60 - m.expiration_value)
            <= 0.5 * power(10, -(CASE WHEN m.asset IN ('BTC','ETH') THEN 2 ELSE 4 END)) + 1e-9
            THEN m.close_ts END) matched
    FROM m JOIN idx USING (asset) LEFT JOIN s ON s.index_id = idx.index_id AND s.close_ts = m.close_ts GROUP BY 1 ORDER BY 1"""
    out = {}
    for asset, n_hours, complete, matched in duckdb.connect().execute(q).fetchall():
        out[asset] = {"settled_hours": n_hours, "complete_cf_windows": complete, "matched_expiration_value": matched,
                      "match_rate_of_complete": round(matched / complete, 5) if complete else None,
                      "coverage": round(complete / n_hours, 4) if n_hours else None}
    return out


report["data_quality_gate"] = data_quality_gate()
log(f"data quality gate: {report['data_quality_gate']}")
for a in args.assets.split(","):
    try:
        report["assets"][a] = run_asset(a)
    except Exception as e:  # noqa: BLE001
        import traceback
        report["assets"][a] = {"error": repr(e), "trace": traceback.format_exc()[-1500:]}
        log(f"{a}: ERROR {e!r}")

# ---- P6 cross-asset: correlation of horizon returns (point-in-time) + joint-vs-independent CVaR stress
from kqt.research import cross_asset as CA  # noqa: E402


def cross_asset_section(assets):
    ts, px = {}, {}
    for a in assets:
        try:
            g = load_grid(BENCHMARK_INDEX[Asset(a)])
        except Exception:  # noqa: BLE001
            continue
        ok = np.asarray(g.valid, bool) & np.isfinite(g.close)
        ts[a], px[a] = np.asarray(g.minute_ts)[ok].astype(np.int64), np.asarray(g.close)[ok]
    if len(ts) < 2:
        return {"insufficient": True, "assets": list(ts)}
    start, end = max(t[0] for t in ts.values()), min(t[-1] for t in ts.values())
    W = 14 * 86_400_000
    snaps, mats = [], []
    for e in range(int(start + W), int(end) + 1, W):           # non-overlapping 14-day windows, no look-ahead
        names, C = CA.horizon_return_corr(px, ts, e, lookback_min=14 * 24 * 60, step=15)
        if len(names) == len(ts):
            mats.append(C)
            snaps.append({"end_ts": e, "pairs": {f"{names[i]}-{names[j]}": round(float(C[i, j]), 3)
                                                  for i in range(len(names)) for j in range(i + 1, len(names))}})
    if not mats:
        return {"insufficient": True, "assets": list(ts)}
    names = CA.horizon_return_corr(px, ts, int(end), lookback_min=14 * 24 * 60, step=15)[0]
    M = np.stack(mats)
    pair_stats = {f"{names[i]}-{names[j]}": {"mean": round(float(M[:, i, j].mean()), 3),
                                              "min": round(float(M[:, i, j].min()), 3),
                                              "max": round(float(M[:, i, j].max()), 3)}
                  for i in range(len(names)) for j in range(i + 1, len(names))}
    # stress: 1 contract long YES at the money (cost $0.50) on every asset, same close hour, latest window
    C_last = mats[-1]
    s0, sig = {}, {}
    for a in names:
        r = np.diff(np.log(px[a][-14 * 24 * 60:]))
        s0[a], sig[a] = float(px[a][-1]), float(np.std(r) / np.sqrt(60.0))    # per-√second
    def cvar(corr):
        smp = CA.joint_settlement_samples(names, corr, s0, sig, 3600.0, n=40000, seed=1)
        pnl = {a: (smp[a] > np.median(smp[a])).astype(float) - 0.5 for a in names}
        return CA.portfolio_cvar(pnl, alpha=0.05)
    cj, ci_ = cvar(C_last), cvar(np.eye(len(names)))
    return {"assets": names, "windows": len(mats), "window_days": 14, "return_step_min": 15,
            "pair_correlation": pair_stats, "latest": snaps[-1],
            "stress_atm_yes_all_assets": {"cvar95_joint": round(cj, 3), "cvar95_if_independent": round(ci_, 3),
                                          "ratio": round(cj / ci_, 2) if ci_ else None,
                                          "note": "1 contract per asset, $0.50 cost, worst-5% mean loss in $"}}


report["cross_asset"] = cross_asset_section(args.assets.split(","))
log(f"cross-asset: {json.dumps({k: v for k, v in report['cross_asset'].items() if k != 'latest'})[:600]}")

# ---- macro event study (FOMC, official calendar) and microstructure (own archive)
cal = json.loads((ROOT / "config" / "macro_calendar.json").read_text())
ev_ms = [int(datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp() * 1000) for e in cal["events"]]
s_btc = load_grid(BENCHMARK_INDEX[Asset.BTC])
report["macro_fomc_btc"] = SG.macro_event_study(s_btc.minute_ts, s_btc.close,
                                                [e for e in ev_ms if s_btc.minute_ts[0] < e < s_btc.minute_ts[-1]],
                                                valid=s_btc.valid)
from sqlalchemy import text  # noqa: E402
with eng.connect() as c:
    ms_rows = [dict(r) for r in c.execute(text("SELECT ts_ms, ticker, yes_bid, yes_ask, yes_bid_size, yes_ask_size "
                                               "FROM market_summaries")).mappings()]
report["microstructure_top_of_book"] = SG.top_of_book_imbalance(ms_rows)

# ---- multiple testing across ALL strategy variants (event-hour aligned P&L, missing = 0)
series = {}
for a, r in report["assets"].items():
    for name, b in ((r.get("tier_q") or {}).get("backtests") or {}).items():
        series[f"{a}:{name}"] = b.pop("_pnl_by_cluster", {})
if series:
    keys = sorted(set().union(*[set(v) for v in series.values()]))
    M = np.array([[series[n].get(k, 0.0) for n in series] for k in keys])
    report["spa"] = E.hansen_spa(M, B=1000) if len(keys) > 20 else {"insufficient": True, "event_hours": len(keys)}
    report["spa"]["variants"] = list(series)

# ---- execution realism (Tier D): markouts of real paper fills + Tier Q assumption vs actual fill price
from kqt.research import execution as X  # noqa: E402
from kqt.storage.store import ArchiveStore  # noqa: E402
with eng.connect() as c:
    fills = [dict(r) for r in c.execute(text(
        "SELECT o.ticker, o.side, CAST(o.avg_price AS REAL) price, o.updated_ts_ms ts_ms, "
        "  substr(o.ticker, 1, length(o.ticker) - length(replace(o.ticker, rtrim(o.ticker, replace(o.ticker, '-', '')), ''))) ev, "
        "  CASE WHEN p.status='settled' THEN CAST(p.payout AS REAL)/CAST(p.qty AS REAL) END payout_per_contract "
        "FROM paper_orders o LEFT JOIN paper_positions p ON p.ticker=o.ticker AND p.side=o.side "
        "WHERE o.status IN ('filled','partial') AND o.avg_price IS NOT NULL")).mappings()]
for f in fills:
    f["cluster"] = f["ticker"].rsplit("-", 1)[0]
store = ArchiveStore(eng, ROOT / "data" / "parquet")
summ = {}
t0f = min((f["ts_ms"] for f in fills), default=0)
for r in store.iter_rows("market_summaries", t0f - 60_000, int(time.time() * 1000),
                         columns=None, where=lambda r: r["yes_bid"] is not None and r["yes_ask"] is not None):
    summ.setdefault(r["ticker"], []).append((r["ts_ms"], (float(r["yes_bid"]) + float(r["yes_ask"])) / 2))
summ = {k: (np.array([a for a, _ in sorted(v)]), np.array([b for _, b in sorted(v)])) for k, v in summ.items()}
import duckdb  # noqa: E402
cq = duckdb.connect().execute(f"SELECT ticker, end_ts, yes_ask, yes_bid, volume FROM read_parquet('{R}/candles/*/*.parquet', union_by_name=true) "
                              "WHERE yes_ask IS NOT NULL ORDER BY ticker, end_ts").fetchnumpy()
cidx = {}
_tk = cq["ticker"]
_b = np.r_[0, np.nonzero(_tk[1:] != _tk[:-1])[0] + 1, len(_tk)]
for a_, b_ in zip(_b[:-1], _b[1:]):
    cidx[_tk[a_]] = (cq["end_ts"][a_:b_].astype(np.int64), cq["yes_ask"][a_:b_], cq["yes_bid"][a_:b_], cq["volume"][a_:b_])


def nq_global(ticker, ts):
    q = cidx.get(ticker)
    if q is None:
        return None
    j = np.searchsorted(q[0], ts, side="right")
    if j >= len(q[0]) or q[0][j] - ts > 120_000 or not np.isfinite(q[2][j]):
        return None
    return float(q[1][j]), float(q[2][j]), float(q[3][j] or 0), int(q[0][j])


mk = X.markouts(fills, summ)
tq_vs = X.tierq_vs_actual(fills, nq_global)
report["execution_tier_d"] = {"markouts": mk, "tierq_vs_actual": tq_vs, "b8": X.b8_from(mk, tq_vs),
                              "note": "paper fills since 2026-11-23 (A-1.0/A-1.1); small sample"}

# ---- acceptance (frozen criteria) + registry status — every criterion fed with its actual evidence
verdicts = {}
for a, r in report["assets"].items():
    tq = r.get("tier_q") or {}
    ii = tq.get("incremental_information") or {}
    for name, b in (tq.get("backtests") or {}).items():
        pci = b.get("pnl_per_trade_ci") or {}
        res = {
            "oos_days": 0,                         # Tier Q runs are EXPLORATORY: never counted toward B1
            "traded_event_hours": b.get("n_clusters", 0),
            "logloss_improvement_ci": ii.get("logloss_improvement_ci", {}) if "stacked" in name else {},
            "logloss_improvement_traded_ci": {},
            "stacking_c_ci": ii.get("c_ci", {}) if "stacked" in name else {},
            "calibration_traded": b.get("calibration_traded", {}),
            "realized_edge": {**(b.get("realized_edge_ci") or {}), "predicted": b.get("predicted_edge_mean")},
            "pnl": {"lo": pci.get("lo"), "profit_factor": b.get("profit_factor"),
                    "positive_fold_share": b.get("positive_fold_share"), "ex_top1pct": b.get("ex_top1pct_total"),  # None ≠ 0 %
                    "max_drawdown_frac": b.get("max_drawdown_frac")},
            "spa_p": (report.get("spa") or {}).get("p_value"),
            "execution": report["execution_tier_d"]["b8"],
            # no frozen portfolio-CVaR threshold exists and no portfolio-level
            # backtest ran: B9's CVaR leg is NOT evaluated (None → INSUFFICIENT-DATA), never assumed True
            "concentration": {"max_event_share": b.get("max_event_share"), "cvar_ok": None},
        }
        v = evaluate_acceptance(res, crit)
        # DESCRIPTIVE ONLY: same frozen thresholds with the B1 sample gate lifted, to show what the available evidence
        # points to. Never used for the verdict or registry status.
        ind = evaluate_acceptance({**res, "oos_days": 10**9, "traded_event_hours": 10**9}, crit)
        v["indicative_if_sample_sufficient"] = {"verdict": ind["verdict"],
                                                "criteria": {c: d["result"] for c, d in ind["criteria"].items()
                                                             if c != "B1_sample_size"}}
        verdicts[f"{a}:{name}"] = v
        reg.set_status(f"{a}:{name}", "A-2.0", "experimental" if v["verdict"] != "rejected" else "rejected",
                       f"Stage 2 run: {v['verdict']}")
report["acceptance"] = verdicts
report["variants_logged"] = reg.n_variants_tried("")
out = R / "reports"
out.mkdir(parents=True, exist_ok=True)
p = out / f"stage2_{time.strftime('%Y%m%d_%H%M')}.json"
p.write_text(json.dumps(report, default=lambda o: o.item() if hasattr(o, "item") else str(o), indent=1))
log(f"report written: {p} ({p.stat().st_size / 1e3:.0f} KB)")
