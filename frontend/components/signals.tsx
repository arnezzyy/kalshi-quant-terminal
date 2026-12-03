"use client";
import { useEffect, useRef } from "react";
import { ColorType, createChart, LineSeries, HistogramSeries, UTCTimestamp } from "lightweight-charts";
import { etChartLocalization, etTickFormatter } from "@/lib/api";

export const TIER_STYLE: Record<string, string> = {
  VALIDATED: "bg-emerald-600 text-white",
  EXPERIMENTAL: "bg-amber-700/80 text-amber-50",
  WATCHLIST: "bg-sky-900/70 text-sky-200",
  NO_TRADE: "bg-zinc-800 text-zinc-400",
};
const TIER_SHORT: Record<string, string> = {
  VALIDATED: "VALIDATED", EXPERIMENTAL: "EXPERIMENTAL", WATCHLIST: "WATCHLIST", NO_TRADE: "NO TRADE",
};

export function TierBadge({ tier, long = false }: { tier?: string | null; long?: boolean }) {
  const t = tier ?? "NO_TRADE";
  const label = long ? ({ VALIDATED: "VALIDATED STRATEGY SIGNAL", EXPERIMENTAL: "EXPERIMENTAL PAPER-TRADE CANDIDATE",
    WATCHLIST: "RESEARCH WATCHLIST", NO_TRADE: "NO TRADE" } as any)[t] : TIER_SHORT[t];
  return <span className={`inline-block whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide ${TIER_STYLE[t] ?? TIER_STYLE.NO_TRADE}`}>{label}</span>;
}

const CAUTION_LABEL: Record<string, string> = {
  low_info_asset: "BTC/ETH: no extra info", longshot: "longshot <70¢", wide_spread: "wide spread",
  late: "≤10 min", stale_book: "stale book", related_strikes: "related strikes",
};
export function Cautions({ c, text }: { c?: string[]; text?: string[] }) {
  if (!c?.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {c.map((x, i) => (
        <span key={x} title={text?.[i] ?? x} className="cursor-help rounded border border-amber-800/70 px-1 text-[10px] text-amber-300">⚠ {CAUTION_LABEL[x] ?? x}</span>
      ))}
    </span>
  );
}

const CHECK_LABEL: Record<string, string> = {
  rules: "settlement rule", benchmark: "official benchmark", model: "model forecast", book_fresh: "book synced",
  spread: "spread", liquidity: "depth", time: "time to close", news: "news/macro", risk: "risk limits", edge: "net EV > margin",
};
export function Checks({ checks }: { checks?: Record<string, boolean> }) {
  if (!checks) return null;
  return (
    <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-[11px] sm:grid-cols-5">
      {Object.entries(CHECK_LABEL).map(([k, l]) => (
        <span key={k} className={checks[k] ? "text-emerald-300" : "text-rose-300"}>{checks[k] ? "✓" : "✗"} {l}</span>
      ))}
    </div>
  );
}

export function ValidationBanner({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`rounded border border-amber-800/70 bg-amber-950/30 ${compact ? "px-2 py-1" : "p-2"} text-[11px] text-amber-200`}>
      <b>UNVALIDATED — paper / shadow only.</b> No strategy has passed the frozen statistical criteria (Stage 2: 0 of 15).
      EXPERIMENTAL candidates pass the engine&apos;s data, liquidity, fee, uncertainty and risk filters but have no
      demonstrated edge; WATCHLIST items are discrepancies, not executable value. Real-money trading is disabled in the backend.
    </div>
  );
}

/** Minimal time-series chart (lines and/or histogram) for analytics panels. */
export function MiniChart({ lines = [], hist, height = 180 }: {
  lines?: { data: [number, number][]; color: string; title?: string }[];
  hist?: { data: [number, number][]; title?: string };
  height?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current) return;
    const ch = createChart(ref.current, {
      height, layout: { background: { type: ColorType.Solid, color: "#0c0c0f" }, textColor: "#a1a1aa" },
      grid: { vertLines: { color: "#18181b" }, horzLines: { color: "#18181b" } },
      timeScale: { timeVisible: true, borderColor: "#27272a", tickMarkFormatter: etTickFormatter }, rightPriceScale: { borderColor: "#27272a" },
      localization: etChartLocalization,
    });
    const clean = (d: [number, number][]) => {
      const out: { time: UTCTimestamp; value: number }[] = [];
      for (const [t, v] of d) {
        if (out.length && t <= out[out.length - 1].time) out[out.length - 1] = { time: out[out.length - 1].time, value: v };
        else out.push({ time: t as UTCTimestamp, value: v });
      }
      return out;
    };
    for (const l of lines) ch.addSeries(LineSeries, { color: l.color, lineWidth: 2, title: l.title }).setData(clean(l.data));
    if (hist) {
      const s = ch.addSeries(HistogramSeries, { title: hist.title });
      s.setData(clean(hist.data).map((p) => ({ ...p, color: p.value >= 0 ? "#10b981" : "#f43f5e" })));
    }
    ch.timeScale().fitContent();
    return () => ch.remove();
  }, [lines, hist, height]);
  return <div ref={ref} />;
}
