"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { usePoll } from "@/lib/useLive";
import { fmt, post } from "@/lib/api";
import MarketPicker from "@/components/MarketPicker";
import { Card, Countdown, Empty, Kv } from "@/components/ui";
import { Cautions, Checks, TierBadge } from "@/components/signals";
import { useState } from "react";

function SideBox({ s, chosen }: { s: any; chosen: boolean }) {
  if (!s) return <Empty>—</Empty>;
  return (
    <div className={`rounded border p-2 ${chosen ? "border-emerald-700 bg-emerald-950/30" : "border-zinc-800"}`}>
      <div className="mb-1 text-xs font-semibold">BUY {s.side.toUpperCase()} {chosen && <span className="text-emerald-300">← chosen</span>}</div>
      <Kv k="model P(win)" v={fmt.pct(s.prob, 2)} />
      <Kv k="conservative P (−k·σ)" v={fmt.pct(s.prob_conservative, 2)} />
      <Kv k="best executable ask" v={s.best_ask ?? "—"} />
      <Kv k="depth at best ask" v={s.depth_at_ask} />
      <Kv k="proposed qty" v={s.qty} />
      <Kv k="avg / worst fill" v={`${s.avg_price ?? "—"} / ${s.worst_price ?? "—"}`} />
      <Kv k="fees (incl. rounding)" v={fmt.usd(s.fees_total)} />
      <Kv k="capital required = max loss" v={fmt.usd(s.cash_out)} />
      <Kv k="break-even probability" v={s.break_even_prob ?? "—"} />
      <Kv k="EV / contract (point)" v={s.ev_per_contract ?? "—"} />
      <Kv k="EV / contract (conservative)" v={s.cons_ev_per_contract ?? "—"} />
      <Kv k="conservative EV total" v={fmt.usd(s.cons_ev_total)} />
      <Kv k="return on risk" v={s.return_on_risk != null ? fmt.pct(s.return_on_risk, 2) : "—"} />
      <Kv k="feasible" v={String(s.feasible)} />
      {s.reasons?.length > 0 && <div className="mt-1 text-[11px] text-amber-300">{s.reasons.join("; ")}</div>}
    </div>
  );
}

export default function InspectorView() {
  const sp = useSearchParams();
  const [ticker, setTickerState] = useState<string | null>(sp.get("ticker"));
  const setTicker = (t: string) => { setTickerState(t); window.history.replaceState(null, "", `/inspector?ticker=${t}`); };
  const { data } = usePoll<any>(ticker ? `/api/inspect/${ticker}` : null, 2000);
  const [msg, setMsg] = useState<string | null>(null);
  const d = data?.decision;
  const m = data?.market;
  const paperTrade = async () => {
    const r = await post("/api/paper/trade", { ticker });
    setMsg(r.accepted ? `Paper order ${r.order.status}: ${r.order.filled_qty}/${r.order.qty} @ ${r.order.avg_price ?? "—"}` : `Rejected: ${r.reason} ${(r.reasons ?? []).join("; ")}`);
  };
  return (
    <div className="grid gap-3">
      <MarketPicker ticker={ticker} onChange={setTicker} />
      {!ticker ? <Empty>Select a contract (or click one in the Scanner).</Empty> : !data ? <Empty>Loading…</Empty> : (
        <>
          <Card title={<span className="flex items-center gap-2"><TierBadge tier={data.classification?.tier} long /><span className="text-zinc-200">{data.title}</span></span>}
            right={<span className="text-zinc-400">strategy {data.classification?.strategy ?? "A_digital"} {data.classification?.version ?? ""} · {data.reliability?.status}</span>}>
            <div className="grid gap-3 lg:grid-cols-[2fr_1fr_1fr]">
              <div>
                <div className="mb-1 text-sm text-zinc-200">{data.classification?.why ?? "—"}</div>
                <div className="mb-2 text-[11px] text-zinc-500">{data.classification?.evidence}</div>
                <div className="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">Decision-engine gates</div>
                <Checks checks={data.classification?.checks ?? {}} />
                {data.classification?.model_minus_market != null && (
                  <div className="mt-2 text-xs text-zinc-300">Model − market (YES): <b className="font-mono">{(data.classification.model_minus_market * 100).toFixed(1)} pts</b> · market mid {fmt.pct(data.classification.market_mid)}</div>
                )}
                <div className="mt-2"><Cautions c={data.classification?.cautions} text={data.classification?.caution_text} /></div>
              </div>
              <div>
                <div className="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">Risk warnings</div>
                <ul className="list-disc pl-4 text-[11px] leading-snug text-amber-200">{(data.warnings ?? []).map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>
              </div>
              <div>
                <div className="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">Historical reliability ({m.asset})</div>
                {(() => { const r = data.reliability?.research; const p = data.reliability?.paper; const ci = r?.selection?.realized_edge_ci; return (<>
                  <Kv k="Stage 2 raw-model buys" v={r?.selection?.n ?? "—"} />
                  <Kv k="predicted → realized edge" v={ci ? `${(r.selection.predicted_edge * 100).toFixed(1)}¢ → ${(ci.point * 100).toFixed(1)}¢ [${(ci.lo * 100).toFixed(1)}, ${(ci.hi * 100).toFixed(1)}]` : "—"} />
                  <Kv k="Stage 2 backtest net" v={r?.backtest?.total != null ? `${fmt.usd(r.backtest.total)} / ${r.backtest.trades} trades` : "—"} />
                  <Kv k="model weight vs price (β, fresh)" v={r?.beta_fresh ? `${r.beta_fresh.point.toFixed(2)} [${r.beta_fresh.lo.toFixed(2)}, ${r.beta_fresh.hi.toFixed(2)}]` : "—"} />
                  <Kv k="paper (A-1.x) settled / wins" v={p ? `${p.settled} / ${p.wins}` : "—"} />
                  <Kv k="paper realized P&L" v={p ? fmt.usd(p.realized_pnl) : "—"} />
                  <Kv k="frozen-criteria verdict" v={r?.verdict ?? "—"} />
                </>); })()}
              </div>
            </div>
            {data.conditions && <div className="mt-2 border-t border-zinc-800 pt-2 text-[11px] text-zinc-400"><b className="text-zinc-300">{m.asset} conditions:</b> {data.conditions.states?.join(", ")} — {data.conditions.observations?.join(" ")} <i className="text-zinc-500">{data.conditions.disclaimer}</i></div>}
          </Card>
          {data.detail && data.detail.tier !== "NO_TRADE" && (
            <Card title={<span className="text-zinc-200">Recommendation: {data.detail.recommendation}</span>}
              right={<span>{data.detail.kalshi_url ? <a className="text-sky-300 hover:underline" href={data.detail.kalshi_url} target="_blank" rel="noreferrer">official Kalshi event ↗</a> : `ticker ${m.ticker}`}</span>}>
              <div className="grid gap-3 lg:grid-cols-[2fr_1fr_1fr]">
                <div>
                  <p className="text-xs leading-snug text-zinc-200">{data.detail.explanation?.summary}</p>
                  {data.detail.explanation?.supporting?.length > 0 && <p className="mt-1 text-[11px] text-emerald-300">Supporting: {data.detail.explanation.supporting.join("; ")}</p>}
                  {data.detail.explanation?.opposing?.length > 0 && <p className="text-[11px] text-amber-300">Against: {data.detail.explanation.opposing.join("; ")}</p>}
                  <p className="mt-2 text-[11px] text-zinc-400"><b>Paper status:</b> {data.paper_status}</p>
                  {data.execution_decision && <p className="text-[11px] text-zinc-500">Execution decision: {data.execution_decision.action}{data.execution_decision.reasons?.length ? ` — ${data.execution_decision.reasons.slice(0, 2).join("; ")}` : ""}</p>}
                </div>
                <div>
                  <div className="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">Confidence (signal quality, not win probability)</div>
                  <div className="mb-1 text-sm font-semibold text-zinc-100">{data.detail.confidence?.label}</div>
                  {(data.detail.confidence?.criteria ?? []).map((c: any) => <Kv key={c.name} k={`${c.points > 0 ? "+" : ""}${c.points} ${c.name}`} v={c.note} mono={false} />)}
                  {data.detail.confidence?.cap && <p className="mt-1 text-[11px] text-amber-300">Capped: {data.detail.confidence.cap}</p>}
                </div>
                <div>
                  <div className="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">Trading values ({data.detail.side?.toUpperCase()})</div>
                  <Kv k="entry (best ask)" v={data.detail.price != null ? `$${data.detail.price.toFixed(2)}` : "—"} />
                  <Kv k="limit" v={data.detail.limit_price ?? "—"} />
                  <Kv k="model P / market P" v={`${fmt.pct(data.detail.p_win)} / ${fmt.pct(data.detail.market_p_side)}`} />
                  <Kv k="break-even" v={fmt.pct(data.detail.break_even)} />
                  <Kv k="net edge (point / cons.)" v={`${data.detail.ev_point != null ? (data.detail.ev_point * 100).toFixed(1) + "¢" : "—"} / ${data.detail.cons_ev != null ? (data.detail.cons_ev * 100).toFixed(1) + "¢" : "—"}`} />
                  <Kv k="fees / slippage" v={`${data.detail.fee_per_contract != null ? "$" + data.detail.fee_per_contract.toFixed(3) : "—"} / ${data.detail.slippage != null ? "$" + data.detail.slippage.toFixed(2) : "—"}`} />
                  <Kv k="illustrative size / max loss" v={data.detail.qty ? `${data.detail.qty} / $${data.detail.max_loss?.toFixed(2)}` : "—"} />
                </div>
              </div>
            </Card>
          )}
          <Card title={<span className="text-zinc-200">{m.ticker}</span>} right={<span>closes in <Countdown ts={m.close_time ? Date.parse(m.close_time) / 1000 : null} /> · <Link className="text-sky-300" href={`/chart?ticker=${m.ticker}`}>chart</Link></span>}>
            <div className="grid gap-3 md:grid-cols-3">
              <div>
                <div className={`mb-2 inline-block rounded px-2 py-1 text-sm font-bold ${d?.action === "TRADE" ? "bg-emerald-700" : "bg-zinc-700"}`}>{d?.action ?? "—"}{d?.side ? ` ${d.side.toUpperCase()} ×${d.qty} ≤ ${d.entry_price}` : ""}</div>
                <Kv k="strike" v={`${m.strike_type} ${m.floor_strike ?? ""} ${m.cap_strike ?? ""}`} />
                <Kv k="benchmark" v={m.benchmark_index ?? "—"} />
                <Kv k="rule verified" v={`${m.rule_verified} (${m.rule_reason})`} mono={false} />
                <Kv k="status" v={m.status} />
                <Kv k="model P(YES) ± σ" v={d?.prob_yes != null ? `${fmt.pct(d.prob_yes, 2)} ± ${fmt.pct(d.uncertainty, 2)}` : "—"} />
                <Kv k="news risk" v={data.news_risk?.block ? `BLOCK: ${data.news_risk.reason}` : data.news_risk?.elevated ? "elevated (σ × 1.5)" : "calm"} mono={false} />
                {d?.reasons?.length > 0 && <div className="mt-2 rounded bg-zinc-800/60 p-2 text-[11px] text-amber-200">Gates: {d.reasons.join(" · ")}</div>}
                <button onClick={paperTrade} disabled={d?.action !== "TRADE"} className="mt-2 rounded bg-violet-700 px-2 py-1 text-xs disabled:opacity-40">Paper-trade this decision (simulated · unvalidated)</button>
                {msg && <div className="mt-1 text-[11px] text-zinc-300">{msg}</div>}
                <p className="mt-2 text-[11px] text-zinc-500">Manual paper orders still pass the decision engine, risk limits and the emergency stop. Real-money execution is disabled in the backend. No strategy is statistically validated.</p>
              </div>
              <SideBox s={d?.yes} chosen={d?.side === "yes"} />
              <SideBox s={d?.no} chosen={d?.side === "no"} />
            </div>
            <p className="mt-3 text-[11px] leading-snug text-zinc-400">{d?.explanation}</p>
          </Card>
          <div className="grid gap-3 lg:grid-cols-2">
            {data.strategies.map((s: any, i: number) => (
              <Card key={i} title={`${s.strategy} · ${s.version}`} right={s.validated ? "validated" : "NOT validated"}>
                {s.prob_yes != null && <Kv k="P(YES)" v={fmt.pct(s.prob_yes, 2)} />}
                {s.uncertainty != null && <Kv k="uncertainty" v={fmt.pct(s.uncertainty, 2)} />}
                {s.data_freshness_s != null && <Kv k="data freshness" v={`${Number(s.data_freshness_s).toFixed(1)}s`} />}
                {s.valid_until_ms && <Kv k="valid until" v={fmt.time(s.valid_until_ms)} />}
                {s.constraint && <Kv k="constraint" v={JSON.stringify(s.constraint)} />}
                {s.members && Object.entries(s.members).map(([k, v]: any) => <Kv key={k} k={`member ${k}`} v={fmt.pct(v, 2)} />)}
                {s.window && <Kv k="window" v={`S0=${s.window.s0} · ${s.window.obs_count}/60 obs · ${Math.round(s.window.secs_to_close)}s`} />}
                <details className="mt-1 text-[11px] text-zinc-400"><summary className="cursor-pointer">features</summary>
                  <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(s.features ?? {}, null, 1)}</pre></details>
                <p className="mt-1 text-[11px] text-zinc-400">{s.explanation}</p>
                <p className="text-[10px] text-zinc-600">{s.validation_note}</p>
              </Card>
            ))}
          </div>
          <div className="grid gap-3 lg:grid-cols-3">
            <Card title="Order book (bids per side; YES ask = 1 − NO bid)">
              {data.book ? (
                <table className="kqt"><thead><tr><th>YES bid</th><th>size</th><th>YES ask</th><th>size</th></tr></thead>
                  <tbody>{Array.from({ length: Math.max(data.book.yes_bids.length, data.book.yes_asks.length) }).map((_, i) => (
                    <tr key={i}><td className="text-emerald-300">{data.book.yes_bids[i]?.[0] ?? ""}</td><td>{data.book.yes_bids[i]?.[1] ?? ""}</td>
                      <td className="text-rose-300">{data.book.yes_asks[i]?.[0] ?? ""}</td><td>{data.book.yes_asks[i]?.[1] ?? ""}</td></tr>))}</tbody></table>
              ) : <Empty>No book.</Empty>}
              <div className="mt-1 text-[11px] text-zinc-500">synced={String(data.book?.synced)} · age {data.book?.age_s?.toFixed?.(1) ?? "—"}s · imbalance {data.book?.imbalance?.toFixed?.(2) ?? "—"}</div>
            </Card>
            <Card title="Fees · risk limits · engine params">
              {Object.entries(data.fees).map(([k, v]: any) => <Kv key={k} k={`fee ${k}`} v={String(v)} />)}
              {Object.entries(data.risk_limits).map(([k, v]: any) => <Kv key={k} k={k} v={fmt.usd(v)} />)}
              {Object.entries(data.params).map(([k, v]: any) => <Kv key={k} k={k} v={String(v)} />)}
            </Card>
            <Card title="Strategy C — cross-strike (this event)">
              {data.cross_strike.length === 0 ? <Empty>No inconsistencies / executable arbitrage detected.</Empty> :
                data.cross_strike.map((c: any, i: number) => <div key={i} className="mb-2 text-[11px] text-zinc-300">{c.explanation}</div>)}
            </Card>
          </div>
          <Card title="Contract rules (verbatim from Kalshi)"><p className="text-xs text-zinc-400">{m.rules_primary}</p></Card>
        </>
      )}
    </div>
  );
}
