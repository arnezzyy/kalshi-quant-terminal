"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useLive, usePoll } from "@/lib/useLive";
import { fmt } from "@/lib/api";
import { Card, Empty } from "@/components/ui";
import { Cautions, TierBadge, ValidationBanner } from "@/components/signals";

const ORDER: Record<string, number> = { VALIDATED: 0, EXPERIMENTAL: 1, WATCHLIST: 2, NO_TRADE: 3 };
const CHECKS = ["rules", "benchmark", "model", "book_fresh", "spread", "liquidity", "time", "news", "risk", "edge"];

export default function Scanner() {
  const { status } = useLive();
  const { data } = usePoll<any[]>("/api/markets", 2000);
  const [asset, setAsset] = useState("ALL");
  const [tier, setTier] = useState("SIGNALS");
  const [maxSpread, setMaxSpread] = useState(0.10);
  const [minDepth, setMinDepth] = useState(0);
  const [maxMins, setMaxMins] = useState(120);
  const [twoSided, setTwoSided] = useState(true);
  const rows = useMemo(() => (data ?? []).filter((m) => {
    const t = m.classification?.tier ?? "NO_TRADE";
    if (tier === "SIGNALS" && t === "NO_TRADE") return false;
    if (!["SIGNALS", "ALL"].includes(tier) && t !== tier) return false;
    if (asset !== "ALL" && m.asset !== asset) return false;
    if (twoSided && (m.best_yes_bid == null || m.best_yes_ask == null)) return false;
    if (m.spread != null && Number(m.spread) > maxSpread + 1e-9) return false;
    if (Number(m.side_detail?.depth_at_ask ?? Math.max(Number(m.depth_yes ?? 0), Number(m.depth_no ?? 0))) < minDepth) return false;
    return m.secs_to_close != null && m.secs_to_close > 0 && m.secs_to_close <= maxMins * 60;
  }).sort((a, b) => {
    const ta = ORDER[a.classification?.tier ?? "NO_TRADE"], tb = ORDER[b.classification?.tier ?? "NO_TRADE"];
    if (ta !== tb) return ta - tb;
    const ev = Number(b.cons_ev_total ?? 0) - Number(a.cons_ev_total ?? 0);
    if (ev) return ev;
    return Math.abs(b.classification?.model_minus_market ?? 0) - Math.abs(a.classification?.model_minus_market ?? 0);
  }), [data, asset, tier, maxSpread, minDepth, maxMins, twoSided]);

  const sel = "rounded bg-zinc-800 px-2 py-1";
  const counts = status?.tiers ?? {};
  return (
    <div className="grid gap-3">
      <ValidationBanner />
      {status?.paper_blocked && <div className="rounded border border-rose-800 bg-rose-950/40 p-2 text-xs text-rose-200"><b>Paper execution blocked:</b> {status.paper_blocked}. Analysis, ranking and alerts continue — candidates stay EXPERIMENTAL with paper execution shown as blocked.</div>}
      <Card title="Opportunity scanner — all supported hourly contracts, every signal cycle" right={`${rows.length} shown / ${(data ?? []).length} contracts`}>
        <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
          <select className={sel} value={tier} onChange={(e) => setTier(e.target.value)}>
            <option value="SIGNALS">Signals (experimental + watchlist)</option>
            <option value="EXPERIMENTAL">Experimental paper candidates ({counts.EXPERIMENTAL ?? 0})</option>
            <option value="WATCHLIST">Research watchlist ({counts.WATCHLIST ?? 0})</option>
            <option value="VALIDATED">Validated ({counts.VALIDATED ?? 0})</option>
            <option value="NO_TRADE">NO TRADE only</option>
            <option value="ALL">Everything</option>
          </select>
          <select className={sel} value={asset} onChange={(e) => setAsset(e.target.value)}>{["ALL", "BTC", "ETH", "SOL", "XRP", "HYPE"].map((a) => <option key={a}>{a}</option>)}</select>
          <label>max spread <input className={`${sel} w-16`} type="number" step="0.01" value={maxSpread} onChange={(e) => setMaxSpread(Number(e.target.value))} /></label>
          <label>min depth <input className={`${sel} w-16`} type="number" value={minDepth} onChange={(e) => setMinDepth(Number(e.target.value))} /></label>
          <label>closes within (min) <input className={`${sel} w-16`} type="number" value={maxMins} onChange={(e) => setMaxMins(Number(e.target.value))} /></label>
          <label className="flex items-center gap-1"><input type="checkbox" checked={twoSided} onChange={(e) => setTwoSided(e.target.checked)} /> two-sided books only</label>
        </div>
        <p className="mb-2 text-[11px] text-zinc-500">
          Ranking: class (validated → experimental → watchlist → no trade), then conservative total EV after fees, then |model − market|.
          Prices are executable asks (YES ask, or NO ask = 1 − YES bid), never mids. Conservative EV = (model P − k·uncertainty) − all-in cost.
          Filters here only change what you see; they never loosen the engine&apos;s gates.
        </p>
        {rows.length === 0 ? <Empty>{(data ?? []).length ? "NO TRADE — nothing matches. Switch the class filter to “Everything” to see why each contract is rejected." : "Loading markets…"}</Empty> : (
          <div className="max-h-[72vh] overflow-auto">
            <table className="kqt">
              <thead><tr>
                <th>Class</th><th>Contract</th><th>Side</th><th>Entry</th><th>Liquidity</th><th>Model P</th><th>Market P</th><th>±σ</th>
                <th>Fees</th><th>Slip.</th><th>Cons EV/c</th><th>Return/risk</th><th>Closes</th><th>Imbal.</th><th>News</th><th>Event exp.</th><th>Gates</th><th>Paper</th><th>Cautions / why</th>
              </tr></thead>
              <tbody>
                {rows.slice(0, 400).map((m) => {
                  const c = m.classification ?? {}; const sd = m.side_detail ?? {};
                  const side = c.side ?? sd.side; const yes = side === "yes";
                  const pm = m.model_prob_yes; const mid = c.market_mid;
                  const passed = CHECKS.filter((k) => c.checks?.[k]).length;
                  const nr = status?.assets?.[m.asset]?.news_risk;
                  return (
                    <tr key={m.ticker} className={c.tier === "EXPERIMENTAL" ? "bg-amber-950/20" : ""}>
                      <td><TierBadge tier={c.tier} /></td>
                      <td><Link className="text-sky-300 hover:underline" href={`/inspector?ticker=${m.ticker}`} title={m.title}>{m.ticker}</Link>{m.kalshi_url && <a className="ml-1 text-[10px] text-zinc-400 hover:text-sky-300" href={m.kalshi_url} target="_blank" rel="noreferrer" title="official Kalshi event page">Kalshi ↗</a>}<div className="text-[10px] text-zinc-500">{m.title}</div></td>
                      <td className={yes ? "text-emerald-300" : side ? "text-rose-300" : ""}>{side?.toUpperCase() ?? "—"}</td>
                      <td>{m.entry_price ?? sd.best_ask ?? "—"}</td>
                      <td>{sd.depth_at_ask ?? "—"}</td>
                      <td>{pm != null && side ? fmt.pct(yes ? pm : 1 - pm) : pm != null ? fmt.pct(pm) : "—"}</td>
                      <td>{mid != null && side ? fmt.pct(yes ? mid : 1 - mid) : mid != null ? fmt.pct(mid) : "—"}</td>
                      <td>{m.uncertainty != null ? fmt.pct(m.uncertainty) : "—"}</td>
                      <td>{sd.fees_total != null ? fmt.usd(sd.fees_total) : "—"}</td>
                      <td>{sd.slippage != null ? sd.slippage.toFixed(2) : "—"}</td>
                      <td className={["EXPERIMENTAL", "VALIDATED"].includes(c.tier) && Number(sd.cons_ev_per_contract) > 0 ? "text-emerald-300" : "text-zinc-500 line-through decoration-zinc-600"}
                        title={["EXPERIMENTAL", "VALIDATED"].includes(c.tier) ? "executable now" : `not executable: ${(m.reasons ?? []).join("; ") || "engine gates"}`}>{sd.cons_ev_per_contract ?? "—"}</td>
                      <td>{sd.return_on_risk != null ? fmt.pct(sd.return_on_risk) : "—"}</td>
                      <td>{fmt.secs(m.secs_to_close)}</td>
                      <td>{m.imbalance != null ? m.imbalance.toFixed(2) : "—"}</td>
                      <td>{nr?.block ? <span className="text-rose-300">block</span> : nr?.elevated ? <span className="text-amber-300">elevated</span> : "calm"}</td>
                      <td>{m.event_exposure ? fmt.usd(m.event_exposure) : "—"}</td>
                      <td title={CHECKS.filter((k) => c.checks && !c.checks[k]).join(", ") || "all gates pass"}>{c.checks ? `${passed}/10` : "—"}</td>
                      <td title={(m.execution?.blocked_by ?? []).join("; ")}>{!["EXPERIMENTAL", "VALIDATED"].includes(c.tier) ? "—" : m.execution?.permitted ? <span className="text-emerald-300">allowed</span> : <span className="text-rose-300">{(m.execution?.blocked_by?.[0] ?? "blocked").split(" (")[0]}</span>}</td>
                      <td className="max-w-[380px]"><Cautions c={c.cautions} text={c.caution_text} /><div className="truncate text-[10px] text-zinc-500" title={c.why}>{c.why}</div></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
