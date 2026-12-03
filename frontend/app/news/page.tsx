"use client";
import { fmt } from "@/lib/api";
import { useState } from "react";
import { usePoll } from "@/lib/useLive";
import { Card, Empty, Pill } from "@/components/ui";

export default function News() {
  const [asset, setAsset] = useState("ALL");
  const { data } = usePoll<any>(`/api/news${asset === "ALL" ? "" : `?asset=${asset}`}`, 15000);
  return (
    <div className="grid gap-3 lg:grid-cols-[1fr_320px]">
      <Card title="News terminal — risk filter only (no directional use until validated)" right={
        <select className="rounded bg-zinc-800 px-2 py-1" value={asset} onChange={(e) => setAsset(e.target.value)}>
          {["ALL", "BTC", "ETH", "SOL", "XRP", "HYPE"].map((a) => <option key={a}>{a}</option>)}</select>}>
        {!data ? <Empty>Loading…</Empty> : data.items.length === 0 ? <Empty>No items.</Empty> : (
          <div className="max-h-[78vh] overflow-auto">
            {data.items.map((n: any) => (
              <div key={n.id} className="border-b border-zinc-800/70 py-1.5 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="w-36 text-zinc-500">{n.published_ts_ms ? fmt.datetime(n.published_ts_ms) : "no timestamp"}</span>
                  {!n.time_verified && <Pill ok={false}>time unverified</Pill>}
                  <span className={`rounded px-1 text-[10px] uppercase ${n.significance >= 0.8 ? "bg-rose-800" : n.significance >= 0.5 ? "bg-amber-800" : "bg-zinc-700"}`}>{n.category} · {n.significance.toFixed(2)}</span>
                  <span className="text-zinc-400">{n.source}</span>
                  <span className="text-zinc-500">{n.assets.join(" ")}</span>
                </div>
                <a href={n.url} target="_blank" rel="noopener noreferrer nofollow" className="text-zinc-100 hover:text-sky-300">{n.title}</a>
              </div>
            ))}
          </div>
        )}
      </Card>
      <div className="grid content-start gap-3">
        <Card title="Sources">
          {data && Object.entries(data.sources).map(([k, v]: any) => (
            <div key={k} className="flex justify-between py-0.5 text-xs"><span>{k}</span>
              <Pill ok={v.ok}>{v.ok ? `${v.items} items` : "error"}</Pill></div>
          ))}
          <div className="mt-2 text-[11px] text-zinc-500">Duplicates dropped: {data?.duplicates_dropped ?? 0}. External content is untrusted: only title, link, time and keyword tags are used.</div>
        </Card>
        <Card title="Scheduled macro calendar">
          {data?.calendar?.length ? data.calendar.map((e: any, i: number) => <div key={i} className="text-xs">{fmt.datetime(e.ts_ms)} — {e.title}</div>)
            : <div className="text-[11px] text-zinc-500">Empty. Add official FOMC / CPI / jobs release times to <code>config/macro_calendar.json</code> to block entries from −5 to +10 min around each release.</div>}
        </Card>
      </div>
    </div>
  );
}
