"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useLive } from "@/lib/useLive";
import { post } from "@/lib/api";
import { Pill } from "./ui";

const LINKS = [
  ["/", "Overview"], ["/chart", "Charts"], ["/scanner", "Scanner"], ["/inspector", "Strategy Inspector"],
  ["/news", "News"], ["/portfolio", "Portfolio"], ["/alerts", "Alerts"], ["/backtest", "Backtest Lab"], ["/research", "Research"],
  ["/storage", "Storage"], ["/settings", "Settings"],
];

export default function Nav() {
  const path = usePathname();
  const { status, connected, browserAlerts, setBrowserAlerts } = useLive();
  const kill = status?.kill_switch?.on;
  const toggleKill = async () => {
    const on = !kill;
    if (on || window.confirm("Release the emergency stop and allow new paper orders?")) {
      await post("/api/killswitch", { on, reason: on ? "manual (dashboard)" : "manual release" });
    }
  };
  return (
    <nav className="sticky top-0 z-20 flex flex-wrap items-center gap-1 border-b border-zinc-800 bg-zinc-950/95 px-3 py-2 backdrop-blur">
      <span className="mr-3 text-sm font-bold tracking-tight text-zinc-100">KALSHI<span className="text-emerald-400">QT</span></span>
      {LINKS.map(([href, label]) => (
        <Link key={href} href={href}
          className={`rounded px-2 py-1 text-xs ${path === href ? "bg-zinc-800 text-white" : "text-zinc-400 hover:text-zinc-100"}`}>
          {label}
        </Link>
      ))}
      <div className="ml-auto flex items-center gap-2">
        <span className="rounded bg-sky-900/60 px-2 py-0.5 text-[11px] font-semibold uppercase text-sky-200">
          {status?.mode ?? "…"} mode · real-money trading DISABLED
        </span>
        <Pill ok={connected}>{connected ? "backend live" : "backend offline"}</Pill>
        {status?.paper_blocked && <span title={status.paper_blocked}><Pill ok={false}>paper entries blocked</Pill></span>}
        {status?.exchange?.trading_active === false && <span title={status.exchange.note}><Pill ok={null}>Kalshi closed</Pill></span>}
        {status?.storage && (
          <Link href="/storage" title={(status.storage.reasons ?? []).join("; ")}>
            <Pill ok={status.storage.state === "OK" ? true : status.storage.state === "WARN" ? null : false}>
              disk {status.storage.archive_gb} GB · {status.storage.free_gb} GB free{status.storage.state !== "OK" ? ` · ${status.storage.state}` : ""}
            </Pill>
          </Link>
        )}
        <label className="flex cursor-pointer items-center gap-1 text-[11px] text-zinc-400">
          <input type="checkbox" checked={browserAlerts} onChange={(e) => setBrowserAlerts(e.target.checked)} />
          browser alerts
        </label>
        <button onClick={toggleKill}
          className={`rounded px-2 py-1 text-[11px] font-bold uppercase ${kill ? "bg-rose-600 text-white" : "border border-rose-700 text-rose-300 hover:bg-rose-900/40"}`}>
          {kill ? "STOPPED — release" : "Emergency stop"}
        </button>
      </div>
    </nav>
  );
}
