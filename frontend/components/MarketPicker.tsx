"use client";
import { useEffect, useMemo } from "react";
import { usePoll } from "@/lib/useLive";

export function useMarkets() {
  return usePoll<any[]>("/api/markets", 5000);
}

export default function MarketPicker({ ticker, onChange, initialAsset }: { ticker: string | null; onChange: (t: string) => void; initialAsset?: string | null }) {
  const { data } = useMarkets();
  const markets = data ?? [];
  const cur = markets.find((m) => m.ticker === ticker);
  const asset = cur?.asset ?? "BTC";
  const events = useMemo(() => Array.from(new Set(markets.filter((m) => m.asset === asset).map((m) => m.event_ticker))), [markets, asset]);
  const event = cur?.event_ticker ?? events[0];
  const inEvent = markets.filter((m) => m.event_ticker === event)
    .sort((a, b) => Number(a.floor_strike ?? a.cap_strike ?? 0) - Number(b.floor_strike ?? b.cap_strike ?? 0));

  const pickAsset = (a: string) => {
    const cands = markets.filter((m) => m.asset === a && m.secs_to_close > 0 && m.series_ticker.endsWith("D"));
    const best = cands.sort((x, y) => Math.abs(Number(x.best_yes_bid ?? 0) - 0.5) - Math.abs(Number(y.best_yes_bid ?? 0) - 0.5))[0]
      ?? markets.find((m) => m.asset === a);
    if (best) onChange(best.ticker);
  };
  useEffect(() => {
    if (!ticker && markets.length) pickAsset(initialAsset && ["BTC", "ETH", "SOL", "XRP", "HYPE"].includes(initialAsset) ? initialAsset : "BTC");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker, markets.length]);
  const label = (m: any) =>
    m.strike_type === "between" ? `${m.floor_strike}–${m.cap_strike}` : m.strike_type.startsWith("greater") ? `> ${m.floor_strike}` : `< ${m.cap_strike}`;

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {["BTC", "ETH", "SOL", "XRP", "HYPE"].map((a) => (
        <button key={a} onClick={() => pickAsset(a)}
          className={`rounded px-2 py-1 ${a === asset ? "bg-emerald-700 text-white" : "bg-zinc-800 text-zinc-300"}`}>{a}</button>
      ))}
      <select className="rounded bg-zinc-800 px-2 py-1" value={event ?? ""} onChange={(e) => {
        const m = markets.find((x) => x.event_ticker === e.target.value);
        if (m) onChange(m.ticker);
      }}>
        {events.map((e) => <option key={e} value={e}>{e}</option>)}
      </select>
      <select className="max-w-[340px] rounded bg-zinc-800 px-2 py-1" value={ticker ?? ""} onChange={(e) => onChange(e.target.value)}>
        {!cur && <option value="">select contract…</option>}
        {inEvent.map((m) => (
          <option key={m.ticker} value={m.ticker}>
            {label(m)} · bid {m.best_yes_bid ?? "—"} / ask {m.best_yes_ask ?? "—"}{m.model_prob_yes != null ? ` · model ${(m.model_prob_yes * 100).toFixed(1)}%` : ""}
          </option>
        ))}
      </select>
    </div>
  );
}
