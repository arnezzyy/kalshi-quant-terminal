"use client";
import { useEffect, useState } from "react";

export function Card({ title, right, children, className = "" }: { title?: React.ReactNode; right?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-zinc-800 bg-zinc-900/60 ${className}`}>
      {(title || right) && (
        <header className="flex items-center justify-between border-b border-zinc-800 px-3 py-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">{title}</h2>
          <div className="text-xs text-zinc-500">{right}</div>
        </header>
      )}
      <div className="p-3">{children}</div>
    </section>
  );
}

export function Pill({ ok, children }: { ok: boolean | null; children: React.ReactNode }) {
  const c = ok === null ? "bg-zinc-700 text-zinc-300" : ok ? "bg-emerald-900/60 text-emerald-300" : "bg-rose-900/60 text-rose-300";
  return <span className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium ${c}`}>{children}</span>;
}

export function Countdown({ ts }: { ts: number | null | undefined }) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, []);
  if (!ts) return <span className="text-zinc-500">—</span>;
  const s = Math.max(0, Math.floor(ts - now));
  const m = Math.floor(s / 60);
  const cls = s < 90 ? "text-rose-400" : s < 300 ? "text-amber-300" : "text-zinc-200";
  return <span className={`tabular-nums ${cls}`}>{m}:{(s % 60).toString().padStart(2, "0")}</span>;
}

export function Kv({ k, v, mono = true }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex justify-between gap-3 py-0.5 text-xs">
      <span className="text-zinc-500">{k}</span>
      <span className={`${mono ? "font-mono tabular-nums" : ""} text-right text-zinc-200`}>{v}</span>
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="py-6 text-center text-xs text-zinc-500">{children}</div>;
}

export function SimBadge() {
  return <span className="rounded bg-violet-900/60 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-violet-200">Simulated</span>;
}
