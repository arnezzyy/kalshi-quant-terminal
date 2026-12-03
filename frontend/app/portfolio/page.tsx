"use client";
import Link from "next/link";
import { usePoll } from "@/lib/useLive";
import { fmt } from "@/lib/api";
import { useMemo } from "react";
import { Card, Empty, Kv, SimBadge } from "@/components/ui";
import { MiniChart } from "@/components/signals";

function Attribution({ title, g }: { title: string; g?: Record<string, any> }) {
  return (
    <Card title={title}>
      {!g || !Object.keys(g).length ? <Empty>No settled positions.</Empty> : (
        <table className="kqt"><thead><tr><th></th><th>n</th><th>win %</th><th>P&L</th><th>P&L/pos</th><th>return on cost</th><th>PF</th><th>fees</th></tr></thead>
          <tbody>{Object.entries(g).map(([k, v]: any) => (
            <tr key={k}><td className="text-zinc-300">{k}</td><td>{v.n}</td><td>{v.win_rate != null ? (v.win_rate * 100).toFixed(0) + "%" : "—"}</td>
              <td className={v.pnl >= 0 ? "text-emerald-300" : "text-rose-300"}>{fmt.usd(v.pnl)}</td><td>{fmt.usd(v.pnl_per_position)}</td>
              <td>{v.return_on_cost != null ? (v.return_on_cost * 100).toFixed(1) + "%" : "—"}</td><td>{v.profit_factor ?? "—"}</td><td>{fmt.usd(v.fees)}</td></tr>))}</tbody></table>
      )}
    </Card>
  );
}

export default function Portfolio() {
  const { data: sum } = usePoll<any>("/api/paper/summary", 3000);
  const { data: pos } = usePoll<any[]>("/api/paper/positions", 3000);
  const { data: orders } = usePoll<any[]>("/api/paper/orders", 3000);
  const { data: st } = usePoll<any>("/api/status", 10000);
  const open = (pos ?? []).filter((p) => p.status === "open");
  const closed = (pos ?? []).filter((p) => p.status !== "open");
  const unreal = open.reduce((a, p) => a + Number(p.unrealized_mid ?? 0), 0);
  const { data: an } = usePoll<any>("/api/paper/analytics", 10000);
  const eq = useMemo(() => an ? [{ data: an.equity_curve as [number, number][], color: "#38bdf8", title: "equity (realized)" }] : [], [an]);
  const dd = useMemo(() => an ? [{ data: an.drawdown_curve as [number, number][], color: "#f43f5e", title: "drawdown" }] : [], [an]);
  const daily = useMemo(() => an ? { data: (an.daily_pnl as [string, number][]).map(([d, v]) => [Date.parse(d + "T12:00:00Z") / 1000, v] as [number, number]), title: "daily P&L" } : undefined, [an]);
  const S = an?.summary;
  return (
    <div className="grid gap-3">
      <div className="rounded border border-violet-900 bg-violet-950/30 p-2 text-[11px] text-violet-200">
        <b>Simulated account.</b> Real Kalshi.com quotes, locally simulated taker fills. The auto-trading strategy is the A-1.1 control,
        which is <b>not statistically validated</b>{st && st.paper_auto_trade === false ? <b className="text-amber-300"> — automatic entries are currently PAUSED (predictions still recorded)</b> : null} (Stage 2 backtests of the raw model lost money on 4/5 assets). New experimental strategies run in shadow mode and never place orders. No real orders are ever sent.
      </div>
      {S && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
          {[["equity (incl. unrealized)", fmt.usd(S.equity)], ["realized P&L", fmt.usd(S.realized_pnl)], ["unrealized (mid)", fmt.usd(S.unrealized_mid)],
            ["capital at risk", fmt.usd(S.capital_at_risk)], ["win rate", S.win_rate != null ? (S.win_rate * 100).toFixed(1) + "%" : "—"],
            ["profit factor", S.profit_factor ?? "—"], ["max drawdown", fmt.usd(S.max_drawdown)], ["fees", fmt.usd(S.fees)]].map(([k, v]) => (
            <Card key={k as string}><div className="text-[10px] uppercase text-zinc-500">{k}</div><div className="font-mono text-lg tabular-nums text-zinc-100">{v}</div></Card>
          ))}
        </div>
      )}
      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Equity curve (starting capital + realized P&L, by settlement)" className="lg:col-span-2">{an?.equity_curve?.length ? <MiniChart lines={eq} height={220} /> : <Empty>No settlements yet.</Empty>}</Card>
        <Card title="Drawdown from peak">{an?.drawdown_curve?.length ? <MiniChart lines={dd} height={220} /> : <Empty>—</Empty>}</Card>
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Daily realized P&L (by ET date)">{an?.daily_pnl?.length ? <MiniChart hist={daily} height={180} /> : <Empty>—</Empty>}</Card>
        <Card title="Order lifecycle">
          {an && <>
            <Kv k="orders" v={an.orders.total} />
            {Object.entries(an.orders.by_status).map(([k, v]: any) => <Kv key={k} k={k} v={v} />)}
            <Kv k="fill rate" v={an.orders.fill_rate != null ? (an.orders.fill_rate * 100).toFixed(1) + "%" : "—"} />
            <div className="mt-1 text-[11px] text-zinc-500">Top rejection reasons: {an.orders.top_reject_reasons.map(([r, n]: any) => `${r || "?"} (${n})`).join(" · ") || "none"}</div>
          </>}
        </Card>
        <Card title="Open exposure (max loss)">
          {an && (Object.keys(an.exposure.by_asset).length === 0 ? <Empty>No open positions.</Empty> : <>
            {Object.entries(an.exposure.by_asset).map(([k, v]: any) => <Kv key={k} k={k} v={fmt.usd(v)} />)}
            <div className="mt-1 border-t border-zinc-800 pt-1 text-[11px] text-zinc-400">By event: {Object.entries(an.exposure.by_event).map(([k, v]: any) => `${k} ${fmt.usd(v)}`).join(" · ")}</div>
          </>)}
        </Card>
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        <Attribution title="By strategy version" g={an?.by_version} />
        <Attribution title="By asset" g={an?.by_asset} />
        <Attribution title="By entry price (side bought)" g={an?.by_entry_price} />
        <Attribution title="By side" g={an?.by_side} />
      </div>
      <Attribution title="By settlement hour (ET)" g={an?.by_close_hour_et} />
      <div className="grid gap-3 md:grid-cols-4">
        <Card title={<span>Paper account <SimBadge /></span>}>
          {sum && <>
            <Kv k="starting capital" v={fmt.usd(sum.starting_capital)} /><Kv k="cash" v={fmt.usd(sum.cash)} />
            <Kv k="realized P&L" v={fmt.usd(sum.realized_pnl)} /><Kv k="unrealized (mid)" v={fmt.usd(unreal)} />
            <Kv k="max drawdown (realized)" v={fmt.usd(sum.max_drawdown_realized)} /><Kv k="fees" v={fmt.usd(sum.fees_paid)} />
          </>}
        </Card>
        <Card title="Aggregate risk">
          {sum && <>
            <Kv k="open exposure (max loss)" v={fmt.usd(sum.open_cost)} />
            <Kv k="open positions" v={sum.open_positions} />
            <Kv k="realized today" v={fmt.usd(sum.realized_today)} />
            <Kv k="settled (wins)" v={`${sum.settled_positions} (${sum.wins})`} />
            <Kv k="emergency stop" v={sum.kill_switch ? "ENGAGED" : "off"} />
          </>}
        </Card>
        <Card title="Kalshi account (read-only)">
          <Kv k="prod auth" v={st?.auth?.prod ? (st.auth.prod.ok ? `OK · balance $${st.auth.prod.balance_dollars ?? "?"}` : st.auth.prod.detail) : "—"} mono={false} />
          <Kv k="demo auth" v={st?.auth?.demo ? (st.auth.demo.ok ? `OK · balance $${st.auth.demo.balance_dollars ?? "?"}` : st.auth.demo.detail) : "—"} mono={false} />
          <p className="mt-1 text-[11px] text-zinc-500">Real order/position reconciliation is a Stage 3 feature; nothing is ever submitted to Kalshi in Stage 1.</p>
        </Card>
        <Card title="Fill model">
          <p className="text-[11px] leading-snug text-zinc-400">Taker IOC at a limit; 500 ms latency; walks the <i>post-latency</i> observed book; only displayed depth fills; partial fills allowed; quadratic fees with cent rounding; queue position / hidden liquidity / maker fills not modelled. See docs/PAPER_FILLS.md.</p>
        </Card>
      </div>
      <Card title="Open positions" right={`${open.length}`}>
        {open.length === 0 ? <Empty>No open paper positions.</Empty> : (
          <table className="kqt"><thead><tr><th>Contract</th><th>Side</th><th>Qty</th><th>Cost (max loss)</th><th>Fees</th><th>Mark bid</th><th>Mark mid</th><th>Unreal. (bid)</th><th>Unreal. (mid)</th><th>Closes</th></tr></thead>
            <tbody>{open.map((p) => (
              <tr key={p.ticker + p.side}><td><Link className="text-sky-300" href={`/inspector?ticker=${p.ticker}`}>{p.ticker}</Link></td><td>{p.side}</td><td>{p.qty}</td>
                <td>{fmt.usd(p.cost)}</td><td>{fmt.usd(p.fees)}</td><td>{p.mark_bid ?? "—"}</td><td>{p.mark_mid ?? "—"}</td>
                <td>{fmt.usd(p.unrealized_bid)}</td><td>{fmt.usd(p.unrealized_mid)}</td><td>{p.close_time ? fmt.hm(Date.parse(p.close_time)) : "—"}</td></tr>))}</tbody></table>
        )}
      </Card>
      <Card title="Settled positions" right={`${closed.length}`}>
        {closed.length === 0 ? <Empty>None yet.</Empty> : (
          <table className="kqt"><thead><tr><th>Contract</th><th>Side</th><th>Qty</th><th>Cost</th><th>Payout</th><th>Realized P&L</th><th>Settled</th></tr></thead>
            <tbody>{closed.map((p) => (
              <tr key={p.ticker + p.side}><td>{p.ticker}</td><td>{p.side}</td><td>{p.qty}</td><td>{fmt.usd(p.cost)}</td><td>{fmt.usd(p.payout)}</td>
                <td className={Number(p.realized_pnl) >= 0 ? "text-emerald-300" : "text-rose-300"}>{fmt.usd(p.realized_pnl)}</td><td>{fmt.time(p.closed_ts_ms)}</td></tr>))}</tbody></table>
        )}
      </Card>
      <Card title="Paper orders (audit trail)" right={`${(orders ?? []).length}`}>
        {!(orders ?? []).length ? <Empty>No paper orders yet.</Empty> : (
          <div className="max-h-96 overflow-auto"><table className="kqt"><thead><tr><th>Time</th><th>Client order id</th><th>Contract</th><th>Side</th><th>Qty</th><th>Limit</th><th>Status</th><th>Filled</th><th>Avg</th><th>Fees</th><th>Note</th></tr></thead>
            <tbody>{(orders ?? []).map((o) => (
              <tr key={o.client_order_id}><td>{fmt.time(o.created_ts_ms)}</td><td className="font-mono text-[10px]">{o.client_order_id}</td><td>{o.ticker}</td><td>{o.side}</td><td>{o.qty}</td><td>{o.limit_price}</td>
                <td>{o.status}</td><td>{o.filled_qty}</td><td>{o.avg_price ?? "—"}</td><td>{fmt.usd(o.fees)}</td><td className="max-w-[280px] truncate text-zinc-500" title={o.reject_reason ?? ""}>{o.reject_reason ?? ""}</td></tr>))}</tbody></table></div>
        )}
      </Card>
    </div>
  );
}
