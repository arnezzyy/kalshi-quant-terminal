"use client";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, IChartApi, LineSeries, LineStyle, UTCTimestamp,
} from "lightweight-charts";
import { etChartLocalization, etTickFormatter, get, fmt } from "@/lib/api";
import { useLive } from "@/lib/useLive";
import MarketPicker from "@/components/MarketPicker";
import { Card, Countdown, Empty, Kv } from "@/components/ui";
import { Cautions, TierBadge } from "@/components/signals";

const RANGES: Record<string, number> = { "15m": 900, "1h": 3600, "3h": 10800 };
type Pt = { time: UTCTimestamp; value: number };
const IND = ["sma", "ema", "vwap", "vol_bands", "momentum", "imbalance", "signals", "news", "paper"] as const;
const IND_LABEL: Record<string, string> = { sma: "SMA 5m", ema: "EMA 15m", vwap: "VWAP (ref)", vol_bands: "±σ to close",
  momentum: "momentum", imbalance: "book imbalance", signals: "signals", news: "news/events", paper: "paper fills" };

const base = (el: HTMLElement, h: number) => createChart(el, {
  height: h, layout: { background: { type: ColorType.Solid, color: "#0c0c0f" }, textColor: "#a1a1aa" },
  grid: { vertLines: { color: "#18181b" }, horzLines: { color: "#18181b" } },
  timeScale: { timeVisible: true, secondsVisible: true, borderColor: "#27272a", tickMarkFormatter: etTickFormatter },
  localization: etChartLocalization,
  rightPriceScale: { borderColor: "#27272a" }, crosshair: { mode: 0 },
});
const dedupe = (arr: Pt[]): Pt[] => arr.filter((p, i) => i === 0 || p.time > arr[i - 1].time);
function sma(points: [number, number][], n: number): Pt[] {
  const out: Pt[] = []; let sum = 0;
  for (let i = 0; i < points.length; i++) {
    sum += points[i][1]; if (i >= n) sum -= points[i - n][1];
    if (i >= n - 1) out.push({ time: points[i][0] as UTCTimestamp, value: sum / n });
  }
  return dedupe(out);
}
function ema(points: [number, number][], n: number): Pt[] {
  const a = 2 / (n + 1); let e: number | null = null; const out: Pt[] = [];
  for (const [t, v] of points) { e = e == null ? v : a * v + (1 - a) * e; out.push({ time: t as UTCTimestamp, value: e }); }
  return dedupe(out);
}

export default function ChartView() {
  const sp = useSearchParams();
  const { settings } = useLive();
  const [ticker, setTickerState] = useState<string | null>(sp.get("ticker"));
  const setTicker = (t: string) => { setTickerState(t); window.history.replaceState(null, "", `/chart?ticker=${t}`); };
  const [range, setRange] = useState("1h");
  const [res, setRes] = useState<"1s" | "1m">("1s");
  const [ind, setInd] = useState<Record<string, boolean>>(() => Object.fromEntries(IND.map((k) => [k, true])));
  const [data, setData] = useState<any>(null);
  const topRef = useRef<HTMLDivElement>(null);
  const momRef = useRef<HTMLDivElement>(null);
  const botRef = useRef<HTMLDivElement>(null);
  const charts = useRef<IChartApi[]>([]);

  useEffect(() => {                                     // defaults from Settings (chart preferences)
    const c = settings?.settings?.chart;
    if (!c) return;
    if (c.timeframe && RANGES[c.timeframe]) setRange(c.timeframe);
    if (c.resolution === "1m" || c.resolution === "1s") setRes(c.resolution);
    if (c.indicators) setInd((cur) => ({ ...cur, ...Object.fromEntries(IND.map((k) => [k, c.indicators[k] ?? cur[k]])) }));
  }, [settings]);

  useEffect(() => {
    if (!ticker) return;
    let alive = true;
    const load = () => get(`/api/chart/${ticker}`).then((d) => alive && setData(d)).catch(() => {});
    load();
    const id = setInterval(load, 3000);
    return () => { alive = false; clearInterval(id); };
  }, [ticker]);

  useEffect(() => {
    if (!data || !topRef.current || !botRef.current || !momRef.current) return;
    charts.current.forEach((c) => c.remove());
    const top = base(topRef.current, 400);
    const mom = base(momRef.current, 130);
    const bot = base(botRef.current, 230);
    charts.current = [top, mom, bot];
    const now = Date.now() / 1000;
    const since = now - RANGES[range];
    const bench: [number, number, number | null][] = (data.benchmark ?? []).filter((p: any) => p[0] >= since);
    const bpts: [number, number][] = bench.map((p) => [p[0], p[1]]);

    let main;
    if (res === "1m") {
      const bars: Record<number, { open: number; high: number; low: number; close: number }> = {};
      for (const [t, v] of bench) {
        const m = Math.floor(t / 60) * 60; const b = bars[m];
        if (!b) bars[m] = { open: v, high: v, low: v, close: v }; else { b.high = Math.max(b.high, v); b.low = Math.min(b.low, v); b.close = v; }
      }
      main = top.addSeries(CandlestickSeries, { upColor: "#10b981", downColor: "#f43f5e", wickUpColor: "#10b981", wickDownColor: "#f43f5e", borderVisible: false, title: "CF RTI 1m" });
      main.setData(Object.entries(bars).map(([t, b]) => ({ time: Number(t) as UTCTimestamp, ...b })));
    } else {
      main = top.addSeries(LineSeries, { color: "#e4e4e7", lineWidth: 2, title: "CF RTI (official)" });
      main.setData(dedupe(bench.map((p) => ({ time: p[0] as UTCTimestamp, value: p[1] }))));
    }
    top.addSeries(LineSeries, { color: "#38bdf8", lineWidth: 1, title: "CF 60s avg" })
      .setData(dedupe(bench.filter((p) => p[2] != null).map((p) => ({ time: p[0] as UTCTimestamp, value: p[2] as number }))));
    if (ind.sma) top.addSeries(LineSeries, { color: "#a78bfa", lineWidth: 1, lineStyle: LineStyle.Dotted, title: "SMA 5m" }).setData(sma(bpts, 300));
    if (ind.ema) top.addSeries(LineSeries, { color: "#f472b6", lineWidth: 1, lineStyle: LineStyle.Dotted, title: "EMA 15m" }).setData(ema(bpts, 900));
    const ref = top.addSeries(LineSeries, { color: "#52525b", lineWidth: 1, title: "Coinbase (ref)" });
    ref.setData(dedupe((data.reference ?? []).filter((p: any) => p[0] >= since).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[1] }))));
    if (ind.vwap) top.addSeries(LineSeries, { color: "#f59e0b", lineWidth: 1, lineStyle: LineStyle.Dashed, title: "VWAP 60m (ref)" })
      .setData(dedupe((data.reference_vwap_60m ?? []).filter((p: any) => p[0] >= since).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[1] }))));
    const host = bench.length ? main : ref;
    if (data.floor_strike) host.createPriceLine({ price: Number(data.floor_strike), color: "#22c55e", lineWidth: 2, lineStyle: LineStyle.Solid, title: "floor strike" });
    if (data.cap_strike) host.createPriceLine({ price: Number(data.cap_strike), color: "#ef4444", lineWidth: 2, lineStyle: LineStyle.Solid, title: "cap strike" });
    const last = bench.length ? bench[bench.length - 1][1] : null;
    if (ind.vol_bands && last && data.vol_per_sqrt_s && data.close_ts) {
      const sd = data.vol_per_sqrt_s * Math.sqrt(Math.max(1, data.close_ts - now));
      for (const k of [1, 2]) {
        main.createPriceLine({ price: last * Math.exp(k * sd), color: "#475569", lineStyle: LineStyle.Dashed, lineWidth: 1, title: `+${k}σ @close` });
        main.createPriceLine({ price: last * Math.exp(-k * sd), color: "#475569", lineStyle: LineStyle.Dashed, lineWidth: 1, title: `-${k}σ @close` });
      }
    }
    const times = bench.map((p) => p[0]);
    const snap = (t: number) => {                       // nearest benchmark time (binary search)
      if (!times.length) return t; let lo = 0, hi = times.length - 1;
      while (lo < hi) { const m = (lo + hi) >> 1; if (times[m] < t) lo = m + 1; else hi = m; }
      return lo > 0 && Math.abs(times[lo - 1] - t) < Math.abs(times[lo] - t) ? times[lo - 1] : times[lo];
    };
    const markers: any[] = [];
    if (ind.news) {
      for (const n of data.news ?? []) { const t = Math.floor(n.published_ts_ms / 1000); if (t >= since) markers.push({ time: t, position: "aboveBar", color: "#f59e0b", shape: "circle", text: "N" }); }
      for (const e of data.calendar ?? []) { const t = Math.floor(e.ts_ms / 1000); if (t >= since && t <= now) markers.push({ time: t, position: "aboveBar", color: "#fb7185", shape: "square", text: e.title.slice(0, 12) }); }
    }
    if (data.window_start_ts && data.window_start_ts <= now) markers.push({ time: Math.floor(data.window_start_ts), position: "belowBar", color: "#38bdf8", shape: "arrowUp", text: "settle window" });
    if (bench.length) createSeriesMarkers(main, markers.map((m) => ({ ...m, time: snap(m.time) as UTCTimestamp })).sort((a, b) => a.time - b.time));

    // momentum panel: 5-minute log move in σ units (σ from the model's per-√s volatility)
    if (ind.momentum && bench.length > 300 && data.vol_per_sqrt_s) {
      const s5 = data.vol_per_sqrt_s * Math.sqrt(300); const out: Pt[] = [];
      for (let i = 300; i < bench.length; i += 5) out.push({ time: bench[i][0] as UTCTimestamp, value: Math.log(bench[i][1] / bench[i - 300][1]) / s5 });
      const ms = mom.addSeries(LineSeries, { color: "#a3e635", lineWidth: 1, title: "5m move (σ)" });
      ms.setData(dedupe(out));
      for (const k of [-2, 0, 2]) ms.createPriceLine({ price: k, color: "#3f3f46", lineStyle: LineStyle.Dotted, lineWidth: 1, title: "" });
    }

    // contract panel: YES bid/ask, model P, model−market, imbalance, signal & paper markers
    const c = (data.contract ?? []).filter((p: any) => p[0] >= since);
    const bid = bot.addSeries(LineSeries, { color: "#10b981", lineWidth: 1, title: "YES bid" });
    const ask = bot.addSeries(LineSeries, { color: "#f43f5e", lineWidth: 1, title: "YES ask" });
    const model = bot.addSeries(LineSeries, { color: "#38bdf8", lineWidth: 2, title: "model P(YES)" });
    bid.setData(dedupe(c.filter((p: any) => p[1] != null).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[1] }))));
    ask.setData(dedupe(c.filter((p: any) => p[2] != null).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[2] }))));
    model.setData(dedupe(c.filter((p: any) => p[3] != null).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[3] }))));
    const diff = bot.addSeries(LineSeries, { color: "#e879f9", lineWidth: 1, lineStyle: LineStyle.Dotted, title: "model − mid", priceScaleId: "diff" });
    diff.setData(dedupe(c.filter((p: any) => p[1] != null && p[2] != null && p[3] != null).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[3] - (p[1] + p[2]) / 2 }))));
    bot.priceScale("diff").applyOptions({ scaleMargins: { top: 0.75, bottom: 0 } });
    if (ind.imbalance) {
      const im = mom.addSeries(LineSeries, { color: "#fbbf24", lineWidth: 1, title: "book imbalance", priceScaleId: "imb" });
      im.setData(dedupe(c.filter((p: any) => p[4] != null).map((p: any) => ({ time: p[0] as UTCTimestamp, value: p[4] }))));
    }
    const cm: any[] = [];
    const ct = (t: number) => (c.length ? c.reduce((b: any, p: any) => (Math.abs(p[0] - t) < Math.abs(b[0] - t) ? p : b))[0] : t);
    if (ind.signals) for (const [t, action, side] of data.signals ?? []) {
      if (t < since) continue;
      cm.push(action === "TRADE"
        ? { time: ct(t), position: side === "yes" ? "belowBar" : "aboveBar", color: "#fbbf24", shape: "circle", text: `signal ${side}` }
        : { time: ct(t), position: "aboveBar", color: "#71717a", shape: "square", text: "no trade" });
    }
    if (ind.paper) for (const o of data.paper_orders ?? []) {
      if (o.created_ts_ms / 1000 < since || o.filled_qty === "0") continue;
      cm.push({ time: ct(Math.floor(o.created_ts_ms / 1000)), position: o.side === "yes" ? "belowBar" : "aboveBar", color: o.side === "yes" ? "#10b981" : "#f43f5e", shape: o.side === "yes" ? "arrowUp" : "arrowDown", text: `paper ${o.side} ${o.filled_qty}@${o.avg_price}` });
    }
    if (cm.length && c.length) createSeriesMarkers(model, cm.map((m) => ({ ...m, time: m.time as UTCTimestamp })).sort((a, b) => a.time - b.time));
    charts.current.forEach((x) => x.timeScale().fitContent());
    return () => { charts.current.forEach((x) => x.remove()); charts.current = []; };
  }, [data, range, res, ind]);

  const mo = data?.model;
  const cl = data?.classification;
  const cond = data?.conditions;
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <MarketPicker ticker={ticker} onChange={setTicker} initialAsset={sp.get("asset")} />
        <div className="flex gap-1 text-xs">
          {Object.keys(RANGES).map((r) => <button key={r} onClick={() => setRange(r)} className={`rounded px-2 py-1 ${r === range ? "bg-zinc-700" : "bg-zinc-900"}`}>{r}</button>)}
          <span className="mx-1 text-zinc-600">|</span>
          {(["1s", "1m"] as const).map((r) => <button key={r} onClick={() => setRes(r)} className={`rounded px-2 py-1 ${r === res ? "bg-zinc-700" : "bg-zinc-900"}`}>{r === "1s" ? "1s line" : "1m candles"}</button>)}
        </div>
        <div className="flex flex-wrap gap-2 text-[11px] text-zinc-400">
          {IND.map((k) => <label key={k} className="flex items-center gap-1"><input type="checkbox" checked={ind[k]} onChange={(e) => setInd({ ...ind, [k]: e.target.checked })} />{IND_LABEL[k]}</label>)}
        </div>
      </div>
      {!ticker ? <Empty>Pick an asset / contract.</Empty> : (
        <div className="grid gap-3 xl:grid-cols-[1fr_340px]">
          <div className="grid gap-2">
            <Card title={`${data?.asset ?? ""} official settlement benchmark (CF RTI) · ${data?.title ?? ""}`} right={<span>closes in <Countdown ts={data?.close_ts} /></span>}>
              {data && (data.benchmark ?? []).length === 0 && <div className="mb-2 text-xs text-amber-300">No official benchmark ticks yet. Grey line = Coinbase reference only (never used for settlement or signals).</div>}
              <div ref={topRef} />
            </Card>
            <Card title="Momentum (5-min move in σ units, analytical) · order-book imbalance (top 3 levels, −1…+1)"><div ref={momRef} /></Card>
            <Card title="Contract: YES bid / ask, model P(YES), model − market (right scale), signal & paper markers"><div ref={botRef} /></Card>
          </div>
          <div className="grid content-start gap-3">
            <Card title="Signal" right={cl && <TierBadge tier={cl.tier} />}>
              {cl ? (<>
                <div className="mb-1 text-[11px] text-zinc-300">{cl.why}</div>
                <Kv k="market mid (YES)" v={cl.market_mid != null ? fmt.pct(cl.market_mid, 1) : "—"} />
                <Kv k="model − market" v={cl.model_minus_market != null ? `${(cl.model_minus_market * 100).toFixed(1)} pts` : "—"} />
                <Kv k="decision" v={data?.decision ? `${data.decision.action}${data.decision.side ? " " + data.decision.side.toUpperCase() : ""}` : "—"} />
                <Kv k="cons. EV/contract" v={data?.decision?.cons_ev_per_contract ?? "—"} />
                <div className="mt-1"><Cautions c={cl.cautions} text={cl.caution_text} /></div>
                <p className="mt-1 text-[10px] text-zinc-500">{cl.evidence}</p>
              </>) : <Empty>No classification yet.</Empty>}
            </Card>
            <Card title="Model vs market">
              {mo ? (<>
                <Kv k="model P(YES)" v={fmt.pct(mo.prob_yes, 2)} />
                <Kv k="uncertainty (1σ)" v={fmt.pct(mo.uncertainty, 2)} />
                {Object.entries(mo.members ?? {}).map(([k, v]: any) => <Kv key={k} k={`· ${k}`} v={fmt.pct(v, 2)} />)}
                <Kv k="S0" v={mo.window?.s0} />
                <Kv k="window ticks observed" v={`${mo.window?.obs_count}/60`} />
                <p className="mt-2 text-[11px] leading-snug text-zinc-400">{mo.explanation}</p>
              </>) : <Empty>No model output (official benchmark or volatility unavailable).</Empty>}
            </Card>
            <Card title="Probability ladder (this event): market mid vs model">
              {(data?.ladder ?? []).filter((r: any) => r.mid != null || r.model != null).length === 0 ? <Empty>No two-sided strikes.</Empty> : (
                <div className="max-h-72 overflow-auto text-[11px]">
                  {(data?.ladder ?? []).filter((r: any) => r.mid != null || r.model != null).map((r: any) => (
                    <div key={r.ticker} className={`grid grid-cols-[90px_1fr] items-center gap-2 py-0.5 ${r.ticker === ticker ? "text-white" : "text-zinc-400"}`}>
                      <span className="truncate font-mono" title={r.ticker}>{r.strike_type === "between" ? `${r.floor}–${r.cap}` : r.floor != null ? `>${r.floor}` : `<${r.cap}`}</span>
                      <div className="relative h-3 rounded bg-zinc-800">
                        {r.mid != null && <div className="absolute inset-y-0 left-0 rounded bg-zinc-500/70" style={{ width: `${r.mid * 100}%` }} title={`market ${fmt.pct(r.mid)}`} />}
                        {r.model != null && <div className="absolute inset-y-0 w-0.5 bg-sky-400" style={{ left: `${r.model * 100}%` }} title={`model ${fmt.pct(r.model)}`} />}
                      </div>
                    </div>
                  ))}
                  <div className="mt-1 text-zinc-500">grey bar = market mid · blue tick = model P(YES)</div>
                </div>
              )}
            </Card>
            {cond && (
              <Card title={`${data.asset} market conditions`}>
                <div className="mb-1 text-xs text-zinc-200">{cond.states?.join(" · ")}</div>
                <ul className="list-disc pl-4 text-[11px] text-zinc-400">{cond.observations?.map((o: string, i: number) => <li key={i}>{o}</li>)}</ul>
                <p className="mt-1 text-[10px] text-zinc-500">{cond.disclaimer}</p>
              </Card>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
