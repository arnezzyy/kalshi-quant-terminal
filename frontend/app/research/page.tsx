"use client";
import { useState } from "react";
import { usePoll } from "@/lib/useLive";
import { fmt } from "@/lib/api";
import { Card, Empty, Kv, Pill } from "@/components/ui";
import ResearchExtension from "@/components/ResearchExtension";

const n = (x: any, d = 4) => (x == null || Number.isNaN(Number(x)) ? "—" : Number(x).toFixed(d));
const ci = (c: any, d = 4) => (c && c.lo != null ? `${n(c.point ?? c.mid, d)} [${n(c.lo, d)}, ${n(c.hi, d)}]` : "—");

function Banner({ tier }: { tier: string }) {
  return (
    <div className="rounded border border-violet-800 bg-violet-950/40 px-3 py-1.5 text-[11px] text-violet-200">
      HISTORICAL / SIMULATED research results · {tier}. Nothing here is live trading or a profitability claim. Strategies stay in shadow mode until validated and approved by you.
    </div>
  );
}

export default function Research() {
  const { data } = usePoll<any>("/api/research/summary", 30000);
  const [asset, setAsset] = useState("BTC");
  if (!data) return <Empty>Loading research summary…</Empty>;
  const rep = data.latest_report;
  const a = rep?.assets?.[asset];
  const validated = (data.strategies ?? []).filter((s: any) => s.status?.startsWith("validated"));
  const others = (data.strategies ?? []).filter((s: any) => !s.status?.startsWith("validated"));
  const volTop = a?.vol ? Object.entries(a.vol).sort((x: any, y: any) => x[1].qlike - y[1].qlike).slice(0, 10) : [];
  const tq = a?.tier_q ?? {};
  return (
    <div className="grid gap-3">
      <Banner tier="Tier Q = historical top-of-book quotes (conservative fills) · Tier D = own order-book archive" />
      <ResearchExtension />
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {["BTC", "ETH", "SOL", "XRP", "HYPE"].map((x) => (
          <button key={x} onClick={() => setAsset(x)} className={`rounded px-2 py-1 ${x === asset ? "bg-emerald-700" : "bg-zinc-800"}`}>{x}</button>))}
        <span className="text-zinc-500">report: {data.report_file?.split("/").pop() ?? "none yet"} · {data.experiments_logged} variants logged (all count toward multiple-testing corrections)</span>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card title="Validated strategies" right={<Pill ok={validated.length > 0}>{validated.length}</Pill>}>
          {validated.length === 0 ? <Empty>None. No strategy has met the frozen Stage 2 acceptance criteria.</Empty> :
            validated.map((s: any) => <Kv key={s.name + s.version} k={`${s.name} ${s.version}`} v={s.status} />)}
        </Card>
        <Card title="Experimental / rejected (shadow only — never trades)">
          <div className="max-h-48 overflow-auto">
            {others.length === 0 ? <Empty>—</Empty> : others.map((s: any) => (
              <div key={s.name + s.version} className="flex justify-between border-b border-zinc-800/60 py-0.5 text-xs">
                <span>{s.name} <span className="text-zinc-500">{s.version}</span></span>
                <span className={s.status === "rejected" ? "text-rose-300" : "text-amber-300"}>{s.status}</span>
              </div>))}
          </div>
        </Card>
      </div>

      {!a ? <Empty>No report for {asset} yet (backfill/research still running).</Empty> : a.error ? (
        <Card title="Error"><pre className="whitespace-pre-wrap text-[11px] text-rose-300">{a.error}</pre></Card>) : (
        <>
          <div className="grid gap-3 lg:grid-cols-2">
            <Card title={`Volatility lab — walk-forward test (${a.folds} folds), lower QLIKE is better`}>
              <div className="mb-1 text-[11px] text-zinc-500">Chosen on validation per fold: {JSON.stringify(a.vol_chosen_counts)}</div>
              <table className="kqt"><thead><tr><th>Forecaster</th><th>QLIKE</th><th>DM vs realized 60m (p)</th><th>bias low/mid/high</th><th>accepted</th></tr></thead>
                <tbody>{volTop.map(([k, v]: any) => (
                  <tr key={k}><td>{k}</td><td>{n(v.qlike, 3)}</td><td>{n(v.dm_vs_realized_60m?.stat, 2)} ({n(v.dm_vs_realized_60m?.p_value, 3)})</td>
                    <td>{n(v.bias_by_regime?.low, 2)} / {n(v.bias_by_regime?.mid, 2)} / {n(v.bias_by_regime?.high, 2)}</td>
                    <td>{v.accepted ? <Pill ok>yes</Pill> : <Pill ok={false}>no</Pill>}</td></tr>))}</tbody></table>
            </Card>
            <Card title="Probability calibration vs official outcomes (out-of-sample)">
              {["chosen", "a11"].map((w) => { const c = a.outcome_calibration?.[w]; return c ? (
                <div key={w} className="mb-2">
                  <div className="text-xs font-semibold">{w === "chosen" ? "Model with validated vol" : "A-1.1-style vol (EWMA 0.97, 1 m)"}</div>
                  <Kv k="rows / event-hours / OOS days" v={`${c.rows} / ${c.event_hours} / ${c.oos_days}`} />
                  <Kv k="log loss · Brier · ECE" v={`${n(c.logloss)} · ${n(c.brier)} · ${n(c.ece)}`} />
                  <Kv k="calibration slope ± se" v={`${n(c.slope?.slope, 3)} ± ${n(c.slope?.slope_se, 3)}`} />
                </div>) : null; })}
              <Kv k="log-loss improvement vs A-1.1 (95% CI, clustered)" v={ci(a.outcome_calibration?.chosen_vs_a11_logloss_improvement_ci)} />
              <Kv k="momentum features over model: Δ log loss" v={ci(a.momentum_over_model?.delta_logloss_ci, 5)} />
            </Card>
          </div>

          <Banner tier={tq.label ?? "Tier Q"} />
          <div className="grid gap-3 lg:grid-cols-3">
            <Card title="Is the market itself calibrated? (favourite–longshot)">
              {(tq.market_calibration ?? []).length === 0 ? <Empty>No Tier Q data yet.</Empty> : (
                <table className="kqt"><thead><tr><th>Price</th><th>n</th><th>mid</th><th>freq YES</th><th>freq − mid</th></tr></thead>
                  <tbody>{tq.market_calibration.map((r: any) => (
                    <tr key={r.bucket}><td>{r.bucket}</td><td>{r.n}</td><td>{n(r.mean_mid, 3)}</td><td>{n(r.freq_yes, 3)}</td>
                      <td className={r.freq_minus_mid > 0 ? "text-emerald-300" : "text-rose-300"}>{n(r.freq_minus_mid, 3)}</td></tr>))}</tbody></table>)}
            </Card>
            <Card title="Does the model add information beyond the price?">
              {tq.incremental_information ? (<>
                <Kv k="stacking coefficient c (95% CI)" v={ci({ point: tq.incremental_information.c_full, ...tq.incremental_information.c_ci }, 3)} />
                <Kv k="OOS log-loss gain vs market" v={ci(tq.incremental_information.logloss_improvement_ci, 5)} />
                <Kv k="OOS rows / event-hours" v={`${tq.incremental_information.oos_rows ?? "—"} / ${tq.incremental_information.oos_event_hours ?? "—"}`} />
                <p className="mt-1 text-[11px] text-zinc-500">c ≈ 0 ⇒ the model&apos;s &quot;cheap&quot; contracts are noise relative to the market. c &gt; 0 with a CI excluding 0 ⇒ genuine information.</p>
              </>) : <Empty>Insufficient quote data.</Empty>}
            </Card>
            <Card title="Cheap vs underpriced — winner's curse on contracts actually bought">
              {["selection_raw_model", "selection_stacked"].map((k) => { const s = tq[k]; return s && !s.insufficient ? (
                <div key={k} className="mb-2 text-xs">
                  <div className="font-semibold">{k === "selection_raw_model" ? "Raw model (A-style)" : "Market-shrunk (stacked)"}</div>
                  <Kv k="trades · event-hours" v={`${s.n} · ${s.event_hours}`} />
                  <Kv k="predicted edge / contract" v={n(s.predicted_edge)} />
                  <Kv k="realized edge (95% CI)" v={ci(s.realized_edge_ci)} />
                  <Kv k="realized ÷ predicted" v={n(s.realized_over_predicted, 2)} />
                </div>) : <div key={k} className="text-[11px] text-zinc-500">{k}: insufficient data</div>; })}
            </Card>
          </div>

          <Card title="Backtests (Tier Q, same decide()/fees/risk as live, next-minute fills) — EXPLORATORY">
            {!tq.backtests ? <Empty>No backtests yet.</Empty> : (
              <table className="kqt"><thead><tr><th>Strategy</th><th>trades</th><th>event-hours</th><th>net P&L</th><th>P&L/trade (95% CI)</th><th>profit factor</th><th>max DD</th><th>pred. edge</th><th>realized edge</th><th>no-fill (moved/stale)</th></tr></thead>
                <tbody>{Object.entries(tq.backtests).map(([k, b]: any) => (
                  <tr key={k}><td>{k}</td><td>{b.trades ?? 0}</td><td>{b.n_clusters ?? "—"}</td><td>{fmt.usd(b.total)}</td><td>{ci(b.pnl_per_trade_ci, 3)}</td>
                    <td>{n(b.profit_factor, 2)}</td><td>{fmt.usd(b.max_drawdown)}</td><td>{n(b.predicted_edge_mean)}</td><td>{n(b.realized_edge_mean)}</td>
                    <td>{b.no_fill_price_moved ?? 0} / {b.no_fill_stale ?? 0}</td></tr>))}</tbody></table>)}
            {tq.cross_strike && <div className="mt-2 text-[11px] text-zinc-400">Cross-strike verticals: {tq.cross_strike.violations_at_decision} below $1 at decision, {tq.cross_strike.still_executable_next_minute} still executable a minute later (mean locked edge {n(tq.cross_strike.mean_locked_edge)}). {tq.cross_strike.note}</div>}
          </Card>
        </>
      )}

      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Macro (FOMC) event study — BTC">
          {rep?.macro_fomc_btc ? (<>
            <Kv k="events" v={rep.macro_fomc_btc.n_events} />
            <Kv k="vol ratio vs same-hour control weeks" v={rep.macro_fomc_btc.insufficient ? "insufficient" : `${n(rep.macro_fomc_btc.mean_ratio, 2)} [${n(rep.macro_fomc_btc.ci?.[0], 2)}, ${n(rep.macro_fomc_btc.ci?.[1], 2)}]`} />
            <p className="text-[11px] text-zinc-500">CPI / NFP not included: bls.gov blocks automated access — official dates needed from you.</p>
          </>) : <Empty>—</Empty>}
        </Card>
        <Card title="Microstructure (Tier D, own archive)">
          {rep?.microstructure_top_of_book ? (rep.microstructure_top_of_book.insufficient ? <Empty>Insufficient data ({rep.microstructure_top_of_book.n} obs).</Empty> : (<>
            <Kv k="observations · markets" v={`${rep.microstructure_top_of_book.n} · ${rep.microstructure_top_of_book.tickers}`} />
            <Kv k="corr(imbalance, next 5 m mid change)" v={n(rep.microstructure_top_of_book.corr, 3)} />
          </>)) : <Empty>—</Empty>}
        </Card>
        <Card title="Multiple testing & acceptance">
          <Kv k="Hansen SPA p (all variants)" v={rep?.spa ? (rep.spa.insufficient ? "insufficient" : n(rep.spa.p_value, 3)) : "—"} />
          <div className="mt-1 max-h-40 overflow-auto text-[11px]">
            {Object.entries(rep?.acceptance ?? {}).map(([k, v]: any) => (
              <div key={k} className="flex justify-between border-b border-zinc-800/60 py-0.5"><span>{k}</span><span className="text-amber-300">{v.verdict}</span></div>))}
          </div>
        </Card>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <Card title="Data-quality gate (A1): recomputed settlement vs Kalshi's official value">
          {!rep?.data_quality_gate ? <Empty>Not run yet.</Empty> : (
            <table className="kqt"><thead><tr><th>Asset</th><th>settled hours</th><th>complete CF windows</th><th>coverage</th><th>matched</th><th>match rate</th></tr></thead>
              <tbody>{Object.entries(rep.data_quality_gate).map(([k, g]: any) => (
                <tr key={k}><td>{k}</td><td>{g.settled_hours}</td><td>{g.complete_cf_windows}</td><td>{n(g.coverage, 3)}</td><td>{g.matched_expiration_value}</td>
                  <td className={g.match_rate_of_complete === 1 ? "text-emerald-300" : "text-amber-300"}>{n(g.match_rate_of_complete, 4)}</td></tr>))}</tbody></table>)}
        </Card>
        <Card title="Execution realism (Tier D: our own paper fills)">
          {!rep?.execution_tier_d ? <Empty>Not run yet.</Empty> : (<>
            <Kv k="paper fills analysed" v={rep.execution_tier_d.markouts?.n_fills} />
            <Kv k="markout 1 min (95% CI)" v={rep.execution_tier_d.markouts?.markout_1m?.insufficient ? "insufficient" : ci(rep.execution_tier_d.markouts?.markout_1m)} />
            <Kv k="markout 5 min (95% CI)" v={rep.execution_tier_d.markouts?.markout_5m?.insufficient ? "insufficient" : ci(rep.execution_tier_d.markouts?.markout_5m)} />
            <Kv k="settlement markout (95% CI)" v={rep.execution_tier_d.markouts?.markout_settlement?.insufficient ? "insufficient" : ci(rep.execution_tier_d.markouts?.markout_settlement)} />
            <Kv k="actual fill − Tier Q assumption" v={rep.execution_tier_d.tierq_vs_actual?.insufficient ? `insufficient (${rep.execution_tier_d.tierq_vs_actual?.n ?? 0} comparable fills)` : `${ci(rep.execution_tier_d.tierq_vs_actual?.actual_minus_tierq_ci)} → ${rep.execution_tier_d.tierq_vs_actual?.interpretation}`} />
            <p className="mt-1 text-[11px] text-zinc-500">Negative markouts = adverse selection. A positive (actual − Tier Q) gap means historical backtests are optimistic by that much per contract. {rep.execution_tier_d.note}</p>
          </>)}
        </Card>
      </div>

      <Card title="Acceptance detail (frozen criteria) — every criterion with its evidence">
        {Object.keys(rep?.acceptance ?? {}).length === 0 ? <Empty>No strategies evaluated yet.</Empty> : (
          <div className="max-h-96 overflow-auto">
            <table className="kqt"><thead><tr><th>Strategy</th><th>verdict</th>{["B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9"].map((b) => <th key={b}>{b}</th>)}</tr></thead>
              <tbody>{Object.entries(rep.acceptance).map(([k, v]: any) => (
                <tr key={k}><td>{k}</td><td className="text-amber-300">{v.verdict}</td>
                  {Object.entries(v.criteria).map(([c, d]: any) => (
                    <td key={c} title={JSON.stringify(d.detail)} className={d.result === "PASS" ? "text-emerald-300" : d.result === "FAIL" ? "text-rose-300" : "text-zinc-500"}>
                      {d.result === "INSUFFICIENT-DATA" ? "insuff." : d.result}</td>))}</tr>))}</tbody></table>
            <p className="mt-1 text-[11px] text-zinc-500">B1 sample size · B2 beats market · B3 information beyond price · B4 calibration on traded contracts · B5 realized ≥ 50% predicted edge · B6 net economics · B7 multiple testing (SPA) · B8 execution realism · B9 concentration. Hover a cell for its evidence.</p>
          </div>)}
      </Card>

      <Card title="Data coverage (compact backfill)">
        <table className="kqt"><thead><tr><th>Dataset</th><th>parts</th><th>rows</th><th>bytes</th><th>first</th><th>last</th></tr></thead>
          <tbody>{(data.backfill_coverage ?? []).map((r: any) => (
            <tr key={r.dataset}><td>{r.dataset}</td><td>{r.parts}</td><td>{Number(r.rows ?? 0).toLocaleString()}</td><td>{(Number(r.bytes ?? 0) / 1e6).toFixed(1)} MB</td><td>{r.first_key}</td><td>{r.last_key}</td></tr>))}</tbody></table>
      </Card>
    </div>
  );
}
