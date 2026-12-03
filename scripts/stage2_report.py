"""Render docs/STAGE2_REPORT.md from the latest research JSON (every number comes from the run's output)."""
import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
rep_path = sorted(glob.glob(str(ROOT / "data/parquet/research/reports/stage2_*.json")))[-1]
r = json.loads(Path(rep_path).read_text())


def f(x, d=4):
    try:
        return "—" if x is None else f"{float(x):.{d}f}"
    except (TypeError, ValueError):
        return str(x)


def ci(c, d=4):
    return "—" if not c or c.get("lo") is None else f"{f(c.get('point'), d)} [{f(c['lo'], d)}, {f(c['hi'], d)}]"


L = [f"<!-- generated from {Path(rep_path).name} -->", "## Research results (auto-generated)", ""]
L += ["### Data quality gate (A1): recomputed settlement vs Kalshi expiration value", "",
      "| Asset | settled hours | complete CF windows | coverage | matched | match rate |", "|---|---|---|---|---|---|"]
for a, g in (r.get("data_quality_gate") or {}).items():
    L.append(f"| {a} | {g['settled_hours']} | {g['complete_cf_windows']} | {f(g['coverage'], 3)} | "
             f"{g['matched_expiration_value']} | {f(g['match_rate_of_complete'], 4)} |")
for a, x in r["assets"].items():
    L += ["", f"### {a}"]
    if x.get("error"):
        L += [f"ERROR: `{x['error']}`"]
        continue
    L += ["", f"**Volatility (P3)** — {x['folds']} walk-forward folds; chosen on validation: `{x['vol_chosen_counts']}`", "",
          "| Forecaster | test QLIKE | DM vs realized-60m (stat, p) | bias low/mid/high | accepted |", "|---|---|---|---|---|"]
    for n, v in sorted(x["vol"].items(), key=lambda kv: kv[1]["qlike"])[:8]:
        b = v["bias_by_regime"]
        L.append(f"| {n} | {f(v['qlike'], 3)} | {f(v['dm_vs_realized_60m']['stat'], 2)}, {f(v['dm_vs_realized_60m']['p_value'], 3)} | "
                 f"{f(b.get('low'), 2)}/{f(b.get('mid'), 2)}/{f(b.get('high'), 2)} | {'yes' if v['accepted'] else 'no'} |")
    oc = x.get("outcome_calibration", {})
    L += ["", "**Probability calibration vs official outcomes (P4, out-of-sample)**", "",
          "| Model | rows | event-hours | OOS days | log loss | Brier | ECE | slope ± se |", "|---|---|---|---|---|---|---|---|"]
    for w, lab in (("chosen", "validated-vol model"), ("a11", "A-1.1-style vol")):
        c = oc.get(w)
        if c:
            L.append(f"| {lab} | {c['rows']} | {c['event_hours']} | {c['oos_days']} | {f(c['logloss'])} | {f(c['brier'])} | "
                     f"{f(c['ece'])} | {f(c['slope'].get('slope'), 3)} ± {f(c['slope'].get('slope_se'), 3)} |")
    L += [f"- Log-loss improvement of validated vol over A-1.1 (95% CI, event-hour clustered): "
          f"{ci(oc.get('chosen_vs_a11_logloss_improvement_ci'), 5)}",
          f"- Momentum/mean-reversion features over the model (Δ log loss, 95% CI): "
          f"{ci((x.get('momentum_over_model') or {}).get('delta_logloss_ci'), 5)}"]
    tq = x.get("tier_q", {})
    L += ["", f"**Tier Q — {tq.get('label', '')}** — rows {tq.get('rows')}, quote days {tq.get('quote_days')}, "
          f"exploratory folds {tq.get('exploratory_folds')}"]
    if tq.get("market_calibration"):
        L += ["", "Market calibration (freq YES − mid by price bucket): " +
              ", ".join(f"{b['bucket']}: {f(b['freq_minus_mid'], 3)} (n={b['n']})" for b in tq["market_calibration"])]
    ii = tq.get("incremental_information") or {}
    if ii and not ii.get("insufficient"):
        L += [f"- Stacking coefficient c (information beyond the price): {f(ii.get('c_full'), 3)} "
              f"[{f(ii['c_ci']['lo'], 3)}, {f(ii['c_ci']['hi'], 3)}]; OOS log-loss gain vs market: "
              f"{ci(ii.get('logloss_improvement_ci'), 5)}"]
    for k in ("selection_raw_model", "selection_stacked"):
        sres = tq.get(k) or {}
        if sres and not sres.get("insufficient"):
            L += [f"- {k}: {sres['n']} buys over {sres['event_hours']} event-hours; predicted edge {f(sres['predicted_edge'])}, "
                  f"realized {ci(sres['realized_edge_ci'])}, realized/predicted {f(sres.get('realized_over_predicted'), 2)}"]
    if tq.get("backtests"):
        L += ["", "| Backtest (Tier Q, exploratory) | trades | event-hours | net P&L | P&L/trade (95% CI) | profit factor | pred. edge | realized edge |",
              "|---|---|---|---|---|---|---|---|"]
        for n, b in tq["backtests"].items():
            L.append(f"| {n} | {b.get('trades', 0)} | {b.get('n_clusters', '—')} | {f(b.get('total'), 2)} | {ci(b.get('pnl_per_trade_ci'), 3)} | "
                     f"{f(b.get('profit_factor'), 2)} | {f(b.get('predicted_edge_mean'))} | {f(b.get('realized_edge_mean'))} |")
    if tq.get("cross_strike"):
        cs = tq["cross_strike"]
        L += [f"- Cross-strike verticals: {cs['violations_at_decision']} below $1 at decision; {cs['still_executable_next_minute']} "
              f"still executable next minute (mean locked edge {f(cs.get('mean_locked_edge'))})."]
ex = r.get("execution_tier_d") or {}
if ex:
    mk, tq = ex.get("markouts", {}), ex.get("tierq_vs_actual", {})
    L += ["", "### Execution realism (Tier D: own paper fills)",
          f"- Paper fills analysed: {mk.get('n_fills')}",
          f"- Markout 1 min: {ci(mk.get('markout_1m')) if not (mk.get('markout_1m') or {}).get('insufficient') else 'insufficient'}; "
          f"5 min: {ci(mk.get('markout_5m')) if not (mk.get('markout_5m') or {}).get('insufficient') else 'insufficient'}; "
          f"settlement: {ci(mk.get('markout_settlement')) if not (mk.get('markout_settlement') or {}).get('insufficient') else 'insufficient'}",
          f"- Actual fill − Tier Q assumed price: "
          f"{ci(tq.get('actual_minus_tierq_ci')) + ' → ' + tq.get('interpretation', '') if not tq.get('insufficient') else 'insufficient (' + str(tq.get('n')) + ' comparable fills)'}"]
m = r.get("macro_fomc_btc") or {}
L += ["", "### Signals across assets",
      f"- FOMC event study (BTC): {m.get('n_events')} events; vol ratio vs control weeks "
      f"{f(m.get('mean_ratio'), 2)} [{f((m.get('ci') or [None])[0], 2)}, {f((m.get('ci') or [None, None])[1], 2)}]",
      f"- Microstructure (own archive): {json.dumps(r.get('microstructure_top_of_book'))[:300]}",
      f"- Hansen SPA across {len((r.get('spa') or {}).get('variants', []))} strategy variants: p = {f((r.get('spa') or {}).get('p_value'), 3)}",
      f"- Total variants logged in the registry: {r.get('variants_logged')}", "", "### Acceptance (frozen criteria)", ""]
xa = r.get("cross_asset") or {}
if xa and not xa.get("insufficient"):
    L[L.index("### Acceptance (frozen criteria)"):L.index("### Acceptance (frozen criteria)")] = [
        "### Correlated positions (P6 cross-asset)",
        f"{xa['windows']} non-overlapping {xa['window_days']}-day windows of {xa['return_step_min']}-min official-index "
        "returns (point-in-time).", "", "| Pair | mean ρ | min | max |", "|---|---|---|---|"] + [
        f"| {k} | {f(v['mean'], 2)} | {f(v['min'], 2)} | {f(v['max'], 2)} |" for k, v in xa["pair_correlation"].items()] + [
        "", f"- Stress — same ATM YES contract on every asset in one hour: CVaR95 "
        f"${f(xa['stress_atm_yes_all_assets']['cvar95_joint'], 2)} jointly vs "
        f"${f(xa['stress_atm_yes_all_assets']['cvar95_if_independent'], 2)} if independent "
        f"(×{f(xa['stress_atm_yes_all_assets']['ratio'], 2)}). Per-asset caps understate joint risk.", ""]

acc = r.get("acceptance") or {}
order = {"validated-historical": 0, "insufficient-data": 1, "rejected": 2}


def bt_of(key):
    a, n = key.split(":", 1)
    return ((r["assets"].get(a) or {}).get("tier_q") or {}).get("backtests", {}).get(n, {})


def rank_key(kv):
    k, v = kv
    b = bt_of(k)
    lo = (b.get("pnl_per_trade_ci") or {}).get("lo")
    n_pass = sum(d["result"] == "PASS" for d in v["criteria"].values())
    return (order.get(v["verdict"], 9), -n_pass, -(lo if lo is not None else -1e9), -(b.get("total") or 0))


L += ["Ranking: verdict, then criteria passed, then lower 95% bound of P&L per trade, then net P&L. "
      "Rank among UNVALIDATED strategies is descriptive only — it is not evidence of profitability.", "",
      "| # | Strategy | verdict | indicative* | trades | net P&L | P&L/trade 95% lo | " + " | ".join(f"B{i}" for i in range(1, 10)) + " | indicative fails* |",
      "|---|---|---|---|---|---|---|" + "---|" * 10]
sym = {"PASS": "✅", "FAIL": "❌", "INSUFFICIENT-DATA": "·"}
for i, (k, v) in enumerate(sorted(acc.items(), key=rank_key), 1):
    b = bt_of(k)
    cells = []
    for j in range(1, 10):
        rs = [d["result"] for c, d in v["criteria"].items() if c.startswith(f"B{j}_")]
        cells.append("".join(sym[x] for x in rs))
    ind = v.get("indicative_if_sample_sufficient") or {}
    fails = [c.split("_")[0] for c, x in (ind.get("criteria") or {}).items() if x == "FAIL"]
    L.append(f"| {i} | {k} | {v['verdict']} | {ind.get('verdict', '—')} | {b.get('trades', 0)} | {f(b.get('total'), 2)} | "
             f"{f((b.get('pnl_per_trade_ci') or {}).get('lo'), 3)} | " + " | ".join(cells) + f" | {', '.join(fails) or '—'} |")
L += ["", "✅ PASS · ❌ FAIL · `·` INSUFFICIENT-DATA (B2 has two parts: all / traded).",
      "\\* *Indicative* = the same frozen thresholds applied with only the B1 sample-size gate lifted. DESCRIPTIVE ONLY: "
      "it shows where the available (too-short) evidence already points; it is not a verdict and changes no status.", "",
      "Missing evidence per criterion (first strategy of each verdict):", ""]
seen = set()
for k, v in sorted(acc.items(), key=rank_key):
    if v["verdict"] in seen:
        continue
    seen.add(v["verdict"])
    L.append(f"- {k}: " + "; ".join(f"{c}={d['result']}" + (f" (missing {', '.join(d['missing'])})" if d.get("missing") else "")
                                     for c, d in v["criteria"].items()))
out = ROOT / "docs" / "STAGE2_RESULTS.md"
out.write_text("\n".join(L) + "\n")
print("wrote", out, len(L), "lines")
