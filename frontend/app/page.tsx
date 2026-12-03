"use client";
import Link from "next/link";
import { useMemo } from "react";
import { useLive, usePoll } from "@/lib/useLive";
import { fmt } from "@/lib/api";
import { Card, Countdown, Empty, Kv, Pill, SimBadge } from "@/components/ui";
import { Cautions, TierBadge, ValidationBanner } from "@/components/signals";

const STATE_STYLE: Record<string, string> = {
  calm: "bg-emerald-950 text-emerald-300", "trending up": "bg-sky-900 text-sky-200", "trending down": "bg-fuchsia-950 text-fuchsia-200",
  volatile: "bg-rose-900 text-rose-200", "volatility expanding": "bg-orange-900 text-orange-200",
  "volatility contracting": "bg-zinc-800 text-zinc-300", illiquid: "bg-amber-950 text-amber-300",
  "event risk": "bg-rose-950 text-rose-300", "warming up": "bg-zinc-800 text-zinc-400",
};
const dec = (v: number | null | undefined) => (v == null ? 2 : v < 10 ? 4 : 2);

export default function Overview() {
  const { status: s, notifications } = useLive();
  const { data: markets } = usePoll<any[]>("/api/markets", 4000);
  const { data: newsRaw } = usePoll<any>("/api/news?limit=12", 30000);
  const news: any[] = Array.isArray(newsRaw) ? newsRaw : (newsRaw?.items ?? []);
  const { data: an } = usePoll<any>("/api/paper/analytics", 15000);
  const ranked = useMemo(() => (markets ?? [])
    .filter((m) => ["VALIDATED", "EXPERIMENTAL", "WATCHLIST"].includes(m.classification?.tier) && m.secs_to_close > 0)
    .sort((a, b) => {
      const o = { VALIDATED: 0, EXPERIMENTAL: 1, WATCHLIST: 2 } as any;
      const d = o[a.classification.tier] - o[b.classification.tier];
      if (d) return d;
      return Number(b.cons_ev_total ?? 0) - Number(a.cons_ev_total ?? 0)
        || Math.abs(b.classification.model_minus_market ?? 0) - Math.abs(a.classification.model_minus_market ?? 0);
    }), [markets]);
  if (!s) return <Empty>Connecting to backend… start it with <code>scripts/backend_ctl.sh start</code></Empty>;
  const assets = Object.entries(s.assets ?? {}) as [string, any][];
  const tiers = s.tiers ?? {};
  const corr = s.cross_corr?.pairs ? Object.entries(s.cross_corr.pairs) as [string, number][] : [];
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {(["VALIDATED", "EXPERIMENTAL", "WATCHLIST", "NO_TRADE"] as const).map((t) => (
          <span key={t} className="flex items-center gap-1 text-xs"><TierBadge tier={t} /><b className="tabular-nums">{tiers[t] ?? 0}</b></span>
        ))}
        <span className="text-[11px] text-zinc-500">signal cycle {s.signal_cycle_ms ? `${s.signal_cycle_ms.toFixed(0)} ms` : "—"} · {Object.values(s.assets ?? {}).reduce((a: number, v: any) => a + (v.active_markets ?? 0), 0)} live contracts</span>
        <div className="ml-auto w-full lg:w-auto lg:max-w-3xl"><ValidationBanner compact /></div>
      </div>

      {s.exchange?.trading_active === false && (
        <div className="rounded border border-sky-800 bg-sky-950/40 p-2 text-xs text-sky-200"><b>Kalshi exchange closed.</b> {s.exchange.note} Analysis of official benchmarks continues; contract monitoring resumes automatically when markets reopen.</div>
      )}
      {s.paper_blocked && <div className="rounded border border-rose-800 bg-rose-950/40 p-2 text-xs text-rose-200"><b>Paper execution blocked:</b> {s.paper_blocked}. Market analysis, opportunity ranking and Telegram alerts continue.</div>}
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-5">
        {assets.map(([a, v]) => {
          const c = v.conditions;
          const pf = c?.price ?? {};
          return (
            <Card key={a} title={<span className="text-zinc-200">{a} <span className="text-zinc-500">· {v.benchmark_index}</span></span>}
              right={<span title="next hourly close"><Countdown ts={v.next_close_ts} /></span>}>
              <div className="flex items-baseline justify-between">
                <span className="font-mono text-xl tabular-nums text-zinc-100">{v.benchmark_value ? fmt.num(v.benchmark_value, dec(v.benchmark_value)) : "—"}</span>
                <span className={`font-mono text-xs ${(pf.ret_15m ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{pf.ret_15m != null ? `${(pf.ret_15m * 100).toFixed(2)}% 15m` : ""}</span>
              </div>
              <div className="my-1 flex flex-wrap gap-1">
                {(c?.states ?? ["warming up"]).map((x: string) => <span key={x} className={`rounded px-1.5 py-0.5 text-[10px] ${STATE_STYLE[x] ?? "bg-zinc-800"}`}>{x}</span>)}
              </div>
              <div className="mb-1 min-h-8 text-[11px] leading-snug text-zinc-400">{(c?.observations ?? []).slice(0, 2).join(" ")}</div>
              <Kv k="benchmark age" v={v.benchmark_age_s != null ? `${v.benchmark_age_s}s` : "no feed"} />
              <Kv k="vol 15m / long (ann.)" v={pf.vol_15m_ann ? `${fmt.pct(pf.vol_15m_ann, 0)} / ${fmt.pct(pf.vol_long_ann, 0)}` : (v.vol?.annualized_ewma ? fmt.pct(v.vol.annualized_ewma) : "—")} />
              <Kv k="momentum 15m (σ)" v={pf.momentum_z_15m != null ? pf.momentum_z_15m.toFixed(2) : "—"} />
              <Kv k="nearest strike" v={c?.strikes?.distance_sigma_to_close != null ? `${fmt.num(c.strikes.nearest_strike, dec(c.strikes.nearest_strike))} (${c.strikes.distance_sigma_to_close.toFixed(1)}σ)` : "—"} />
              <Kv k="live contracts / two-sided" v={`${v.active_markets} / ${c?.book?.two_sided ?? "—"}`} />
              <Kv k="near-money spread" v={c?.book?.near_money_median_spread != null ? `${(c.book.near_money_median_spread * 100).toFixed(0)}¢` : "—"} />
              <Kv k="taker flow (10m)" v={c?.flow?.pressure != null ? `${c.flow.pressure > 0 ? "YES" : "NO"} ${Math.abs(c.flow.pressure * 100).toFixed(0)}%` : "—"} />
              <div className="mt-1 flex flex-wrap gap-1">
                {v.news_risk?.block ? <Pill ok={false}>news block</Pill> : v.news_risk?.elevated ? <Pill ok={null}>news elevated</Pill> : <Pill ok={true}>news calm</Pill>}
                {c?.next_event && <Pill ok={null}>{c.next_event.name} in {c.next_event.mins}m</Pill>}
                <Link href={`/chart?asset=${a}`} className="text-[11px] text-sky-300 hover:underline">chart →</Link>
              </div>
            </Card>
          );
        })}
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        <Card title="Opportunities & research watchlist" right={<Link className="text-sky-300" href="/scanner">full scanner →</Link>} className="xl:col-span-2">
          {ranked.length === 0 ? (
            <Empty>NO TRADE — no contract clears fees + uncertainty + liquidity + risk filters, and no large model–market discrepancy is open.</Empty>
          ) : (
            <div className="max-h-96 overflow-auto">
              <table className="kqt">
                <thead><tr><th>Class</th><th>Contract</th><th>Side</th><th>Entry / ask</th><th>Model P</th><th>Market P</th><th>Cons. EV/c</th><th>Spread</th><th>Closes</th><th>Cautions</th></tr></thead>
                <tbody>
                  {ranked.slice(0, 20).map((m: any) => {
                    const c = m.classification; const yes = c.side === "yes";
                    const mp = m.model_prob_yes; const mid = c.market_mid;
                    return (
                      <tr key={m.ticker}>
                        <td><TierBadge tier={c.tier} /></td>
                        <td><Link className="text-sky-300 hover:underline" href={`/inspector?ticker=${m.ticker}`} title={m.title}>{m.ticker}</Link></td>
                        <td className={yes ? "text-emerald-300" : "text-rose-300"}>{c.side?.toUpperCase()}</td>
                        <td>{m.entry_price ?? (c.side_price != null ? c.side_price.toFixed(2) : "—")}</td>
                        <td>{mp != null ? fmt.pct(yes ? mp : 1 - mp) : "—"}</td>
                        <td>{mid != null ? fmt.pct(yes ? mid : 1 - mid) : "—"}</td>
                        <td>{c.tier === "WATCHLIST" ? <span className="text-zinc-500">n/a</span> : m.cons_ev_per_contract}</td>
                        <td>{m.spread ?? "—"}</td>
                        <td>{fmt.secs(m.secs_to_close)}</td>
                        <td><Cautions c={c.cautions} text={c.caution_text} /></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <Card title={<span>Paper account <SimBadge /> <span className="text-amber-300">A-1.1 control · unvalidated</span></span>} right={<Link className="text-sky-300" href="/portfolio">portfolio →</Link>}>
          <Kv k="auto entries" v={s.paper_auto_trade ? "ON" : <span className="text-amber-300">PAUSED (predictions recorded)</span>} />
          <Kv k="cash" v={fmt.usd(s.paper.cash)} />
          <Kv k="realized P&L" v={<span className={Number(s.paper.realized_pnl) >= 0 ? "text-emerald-300" : "text-rose-300"}>{fmt.usd(s.paper.realized_pnl)}</span>} />
          <Kv k="realized today" v={fmt.usd(s.paper.realized_today)} />
          <Kv k="capital at risk (open)" v={fmt.usd(s.paper.open_cost)} />
          <Kv k="open / settled" v={`${s.paper.open_positions} / ${s.paper.settled_positions}`} />
          <Kv k="win rate" v={an?.summary?.win_rate != null ? fmt.pct(an.summary.win_rate) : "—"} />
          <Kv k="profit factor" v={an?.summary?.profit_factor ?? "—"} />
          <Kv k="max drawdown (realized)" v={fmt.usd(s.paper.max_drawdown_realized)} />
          <Kv k="fees paid" v={fmt.usd(s.paper.fees_paid)} />
          <div className="mt-2 border-t border-zinc-800 pt-2 text-[11px] text-zinc-400">
            Exposure by asset: {an && Object.keys(an.exposure.by_asset).length ? Object.entries(an.exposure.by_asset).map(([k, v]) => `${k} ${fmt.usd(v)}`).join(" · ") : "none"}
          </div>
        </Card>
      </div>

      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Connection & storage health">
          {Object.entries(s.health).map(([k, v]: any) => (
            <div key={k} className="flex items-center justify-between gap-2 py-0.5 text-xs">
              <span className="text-zinc-400">{k.replace("_", " ")}</span>
              <span className="flex min-w-0 items-center gap-2"><span className="truncate text-[11px] text-zinc-500" title={v.detail}>{v.detail}</span><Pill ok={v.ok}>{v.ok ? "OK" : "DOWN"}</Pill></span>
            </div>
          ))}
          <div className="mt-2 border-t border-zinc-800 pt-2">
            <Kv k="Kalshi WS" v={s.ws.connected ? `connected · ${s.ws.markets} mkts · ${s.ws.reconnects} reconnects` : "disconnected"} />
            <Kv k="storage" v={s.storage ? `${s.storage.state} · ${s.storage.archive_gb}/6 GB · ${s.storage.free_gb} GB free (floor 15)` : "—"} />
            <Kv k="Telegram" v={s.notifications.telegram ? `on · ${s.notifications.telegram_sent} sent` : <Link className="text-sky-300" href="/settings">set up →</Link>} />
            <Kv k="alert sensitivity" v={s.notifications.sensitivity} />
            <Kv k="live trading" v={<span className="font-bold text-rose-300">DISABLED</span>} />
          </div>
        </Card>
        <Card title="Cross-asset correlation (1-min returns, trailing 2h)">
          {corr.length === 0 ? <Empty>Warming up (needs 30+ common minutes of official ticks).</Empty> : (
            <div className="grid grid-cols-2 gap-x-4">
              {corr.map(([k, v]) => <Kv key={k} k={k} v={<span className={v > 0.7 ? "text-amber-300" : ""}>{v.toFixed(2)}</span>} />)}
            </div>
          )}
          <p className="mt-2 text-[11px] text-zinc-500">High correlation means same-hour positions across assets behave like one bet (Stage 2: joint tail loss ≈ 1.5× the independent estimate).</p>
        </Card>
        <Card title="News & scheduled events" right={<Link className="text-sky-300" href="/news">all →</Link>}>
          <div className="max-h-64 overflow-auto text-xs">
            {(news ?? []).length === 0 ? <Empty>No recent items.</Empty> : (news ?? []).slice(0, 12).map((n: any) => (
              <div key={n.id} className="border-b border-zinc-800/60 py-1">
                <span className="mr-1 text-zinc-500">{fmt.time(n.published_ts_ms)}</span>
                <span className="mr-1 rounded bg-zinc-800 px-1 text-[10px]">{n.category}</span>
                <a className="text-zinc-200 hover:underline" href={n.url} target="_blank" rel="noreferrer">{n.title}</a>
              </div>
            ))}
          </div>
        </Card>
      </div>

      <Card title="Recent notifications" right={<Link className="text-sky-300" href="/alerts">alert center →</Link>}>
        <div className="max-h-56 overflow-auto text-xs">
          {notifications.length === 0 ? <Empty>No notifications yet.</Empty> : notifications.slice(0, 25).map((n: any, i: number) => (
            <div key={i} className="border-b border-zinc-800/60 py-1">
              <span className="mr-2 text-zinc-500">{fmt.time(n.ts_ms)}</span>
              <span className={`mr-2 rounded px-1 text-[10px] uppercase ${n.severity === "critical" ? "bg-rose-800" : n.severity === "warn" ? "bg-amber-800" : "bg-zinc-700"}`}>{n.kind}</span>
              <span className="text-zinc-200">{n.title}</span>
            </div>
          ))}
        </div>
      </Card>
    </div>
  );
}
