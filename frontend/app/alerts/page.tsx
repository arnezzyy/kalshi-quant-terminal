"use client";
import Link from "next/link";
import { Fragment, useState } from "react";
import { useLive, usePoll } from "@/lib/useLive";
import { fmt, post } from "@/lib/api";
import { Card, Empty } from "@/components/ui";
import { TierBadge } from "@/components/signals";

const KINDS = ["", "opportunity", "opportunity_improved", "opportunity_invalid", "opportunity_expired", "watchlist", "fill", "reject", "settlement",
  "market_move", "news", "feed", "stale", "risk", "storage", "test"];

export default function Alerts() {
  const { status } = useLive();
  const [kind, setKind] = useState("");
  const [tier, setTier] = useState("");
  const [ticker, setTicker] = useState("");
  const q = new URLSearchParams({ limit: "500", ...(kind && { kind }), ...(tier && { tier }), ...(ticker && { ticker }) });
  const { data, reload } = usePoll<any[]>(`/api/notifications/history?${q}`, 5000);
  const [open, setOpen] = useState<number | null>(null);
  const n = status?.notifications;
  const sel = "rounded bg-zinc-800 px-2 py-1 text-xs";
  return (
    <div className="grid gap-3">
      <Card title="Alert center — persistent notification history" right={<span>
        Telegram {n?.telegram ? `on (${n.telegram_sent} sent)` : <Link className="text-sky-300" href="/settings">not configured</Link>} ·
        sensitivity <b>{n?.sensitivity}</b> · tracked {n?.tracked ?? 0} · suppressed by hourly cap {n?.suppressed?.hourly_limit ?? 0} ·{" "}
        <button className="rounded bg-zinc-800 px-2 py-0.5 text-zinc-200 hover:bg-zinc-700" onClick={async () => { await post("/api/notifications/test", { channels: ["inapp", "telegram", "discord"] }); reload(); }}>send test</button>
      </span>}>
        <div className="mb-2 flex flex-wrap gap-2">
          <select className={sel} value={kind} onChange={(e) => setKind(e.target.value)}>{KINDS.map((k) => <option key={k} value={k}>{k || "all kinds"}</option>)}</select>
          <select className={sel} value={tier} onChange={(e) => setTier(e.target.value)}>{["", "EXPERIMENTAL", "WATCHLIST", "VALIDATED"].map((k) => <option key={k} value={k}>{k || "all classes"}</option>)}</select>
          <input className={sel} placeholder="ticker" value={ticker} onChange={(e) => setTicker(e.target.value.trim())} />
          <span className="text-[11px] text-zinc-500">Opportunity alerts are labelled with their class; experimental and watchlist alerts are never claims of proven profit.</span>
        </div>
        {!data ? <Empty>Loading…</Empty> : data.length === 0 ? <Empty>No alerts recorded yet{kind || tier || ticker ? " for this filter" : ""}.</Empty> : (
          <div className="max-h-[75vh] overflow-auto">
            <table className="kqt">
              <thead><tr><th>Time</th><th>Kind</th><th>Class</th><th>Title</th><th>Channels</th><th>Note</th></tr></thead>
              <tbody>
                {data.map((r) => (
                  <Fragment key={r.id}>
                    <tr className="cursor-pointer hover:bg-zinc-800/40" onClick={() => setOpen(open === r.id ? null : r.id)}>
                      <td className="whitespace-nowrap">{fmt.datetime(r.ts_ms)}</td>
                      <td><span className={`rounded px-1 text-[10px] uppercase ${r.severity === "critical" ? "bg-rose-800" : r.severity === "warn" ? "bg-amber-800" : "bg-zinc-700"}`}>{r.kind}</span></td>
                      <td>{r.tier ? <TierBadge tier={r.tier} /> : ""}</td>
                      <td className="text-zinc-200">{r.ticker ? <Link className="hover:underline" href={`/inspector?ticker=${r.ticker}`}>{r.title}</Link> : r.title}</td>
                      <td>{(r.channels ?? []).join(", ")}</td>
                      <td className="text-zinc-500">{r.note ?? ""}</td>
                    </tr>
                    {open === r.id && <tr><td colSpan={6}><pre className="whitespace-pre-wrap text-[11px] text-zinc-400">{r.body}</pre></td></tr>}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <p className="text-[11px] text-zinc-500">Delivery requires the backend to be running and this Mac to be awake and online. Times are shown in US Eastern (ET).</p>
    </div>
  );
}
