"use client";
import { useState } from "react";
import { usePoll } from "@/lib/useLive";
import { fmt, post } from "@/lib/api";
import { Card, Empty, Kv, Pill } from "@/components/ui";

const GB = 1e9;
const gb = (b: any, d = 2) => (b == null ? "—" : `${(Number(b) / GB).toFixed(d)} GB`);
const hrs = (h: any) => (h == null ? "—" : h > 48 ? `${(h / 24).toFixed(1)} days` : `${Number(h).toFixed(1)} h`);

function Bar({ value, max, marks }: { value: number; max: number; marks: { at: number; label: string; color: string }[] }) {
  const pct = Math.min(100, (value / max) * 100);
  return (
    <div className="relative mt-2 h-4 w-full rounded bg-zinc-800">
      <div className="h-4 rounded bg-sky-600" style={{ width: `${pct}%` }} />
      {marks.map((m) => (
        <div key={m.label} className="absolute top-[-4px] h-6 w-px" style={{ left: `${Math.min(100, (m.at / max) * 100)}%`, background: m.color }}>
          <span className="absolute left-1 top-5 whitespace-nowrap text-[10px]" style={{ color: m.color }}>{m.label}</span>
        </div>
      ))}
    </div>
  );
}

export default function Storage() {
  const { data, reload } = usePoll<any>("/api/storage", 10000);
  const [msg, setMsg] = useState<string | null>(null);
  if (!data) return <Empty>Loading storage status…</Empty>;
  const st = data.status ?? {};
  const pol = data.policy ?? {};
  const state = st.state ?? "—";
  const stateOk = state === "OK" ? true : state === "WARN" ? null : false;
  const growthDay = st.growth_bytes_per_day;
  const samples = data.samples ?? [];
  const approve = async (planId: string, bytes: number) => {
    if (!window.confirm(`Permanently delete ${gb(bytes)} of detailed order-book Parquet files in plan ${planId}? Compact summaries are kept. This cannot be undone.`)) return;
    try {
      const r = await post("/api/storage/retention/approve", { plan_id: planId, confirm: true });
      setMsg(`Plan ${planId}: ${r.files_deleted} files deleted, ${gb(r.bytes_freed)} freed.`);
      reload();
    } catch (e) { setMsg(String(e)); }
  };
  const restoreFull = async () => {
    if (!window.confirm("Restore L0 FULL collection (8 focus markets/event, 1 s depth)? The guard will refuse if storage policy still requires protection.")) return;
    try { await post("/api/storage/restore_full", { confirm: true, reason: "dashboard" }); setMsg("Full collection restored."); }
    catch (e) { setMsg(`Refused: ${e}`); }
    reload();
  };
  const makePlan = async () => {
    const r = await post("/api/storage/retention/plan", {});
    setMsg(r.plan_id ? `Plan ${r.plan_id} created (${r.files.length} files, ${gb(r.bytes)}). Review and approve below.` : r.detail);
    reload();
  };
  return (
    <div className="grid gap-3">
      <div className="grid gap-3 md:grid-cols-4">
        <Card title="Storage state" right={<Pill ok={stateOk}>{state}</Pill>}>
          {(st.reasons ?? []).length ? (st.reasons ?? []).map((r: string) => <div key={r} className="text-[11px] text-amber-300">{r}</div>)
            : <div className="text-[11px] text-emerald-300">Within policy.</div>}
          {(st.paused_tables ?? []).length > 0 && <div className="mt-1 text-[11px] text-rose-300">Paused collection: {st.paused_tables.join(", ")}</div>}
          <Kv k="collection level" v={`L${st.level ?? 0} (policy requires ≥ L${st.target_level ?? 0})`} />
          <div className="text-[11px] text-zinc-400">{data.collection_level?.reason} · set by {data.collection_level?.set_by}</div>
          <Kv k="historical backfill allowed" v={st.backfill_allowed ? "yes" : "no"} />
          {st.level > 0 && <button onClick={restoreFull} className="mt-1 rounded border border-zinc-600 px-2 py-0.5 text-[11px]">restore full collection</button>}
        </Card>
        <Card title="Local archive">
          <div className="font-mono text-xl">{gb(st.archive_bytes)}</div>
          <Kv k="hot SQLite (incl. WAL)" v={gb(st.sqlite_bytes)} />
          <Kv k="cold Parquet (ZSTD)" v={gb(st.parquet_bytes)} />
          <Bar value={st.archive_bytes ?? 0} max={pol.hard_gb * GB * 1.15} marks={[
            { at: pol.target_gb * GB, label: `target ${pol.target_gb} GB`, color: "#f59e0b" },
            { at: pol.hard_gb * GB, label: `hard ${pol.hard_gb} GB`, color: "#f43f5e" }]} />
        </Card>
        <Card title="Disk">
          <div className="font-mono text-xl">{gb(st.free_bytes, 1)} <span className="text-xs text-zinc-500">free</span></div>
          <Kv k="disk total" v={gb(st.total_disk_bytes, 0)} />
          <Kv k="free-space floor" v={`${pol.min_free_gb} GB (warn below ${pol.min_free_gb + pol.warn_margin_gb} GB)`} />
          <Bar value={(st.total_disk_bytes ?? 0) - (st.free_bytes ?? 0)} max={st.total_disk_bytes || 1} marks={[
            { at: (st.total_disk_bytes ?? 0) - pol.min_free_gb * GB, label: "floor", color: "#f43f5e" }]} />
        </Card>
        <Card title="Growth & projection">
          <Kv k="archive growth" v={growthDay == null ? "measuring… (needs ≥15 min of samples)" : `${gb(growthDay)}/day`} />
          <Kv k="projection basis" v={st.projection_basis ?? "—"} mono={false} />
          <Kv k="time to hard budget" v={hrs(st.hours_to_hard_budget)} />
          <Kv k="time to free-space floor" v={hrs(st.hours_to_free_floor)} />
          <Kv k="samples" v={samples.length} />
        </Card>
      </div>

      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Retention & collection settings">
          <Kv k="detailed order-book retention" v={`${pol.detail_retention_hours} h`} />
          <Kv k="auto-delete detail after summary" v={pol.auto_delete_detail ? "ON (your opt-in)" : "OFF — needs your approval"} />
          <Kv k="full-depth focus set" v={`${data.focus_markets} markets (${data.recording?.focus_per_event ?? data.focus_per_event}/event now, near the money + open positions)`} mono={false} />
          <Kv k="depth deltas archived" v={data.recording?.archive_depth_deltas ? `yes, netted ${data.recording.net_window_ms} ms` : "no (paused by level)"} mono={false} />
          <Kv k="other markets" v="1-minute top-of-book + model summaries" mono={false} />
          <Kv k="archive delta netting" v={data.delta_netting ? `${data.delta_netting.window_ms} ms · ${data.delta_netting.reduction ?? "—"}× fewer rows` : "—"} />
          <Kv k="SQLite hot window" v="1 h deltas · 2 h snapshots · 6 h other" mono={false} />
          <p className="mt-2 text-[11px] text-zinc-500">Live order books, signals and paper trading always use every tick; these settings only change what is written to disk.</p>
        </Card>
        <Card title="Rotation (SQLite → Parquet)">
          {Object.entries(data.rotation ?? {}).map(([k, v]: any) => <Kv key={k} k={k} v={k === "last_run_ts" && v ? fmt.time(v * 1000) : String(v ?? "—")} />)}
          {Object.keys(data.dropped_rows_while_paused ?? {}).length > 0 && (
            <div className="mt-2 text-[11px] text-rose-300">Rows not recorded while paused: {JSON.stringify(data.dropped_rows_while_paused)}</div>)}
        </Card>
        <Card title="Retention plans (permanent deletion needs your approval)" right={<button onClick={makePlan} className="rounded bg-zinc-800 px-2 py-0.5 text-zinc-200">build plan</button>}>
          <Kv k="detail partitions past retention" v={data.detail_candidates} />
          {(data.retention_plans ?? []).length === 0 ? <Empty>No plans.</Empty> : (data.retention_plans ?? []).map((p: any) => (
            <div key={p.plan_id} className="mt-1 flex items-center justify-between border-t border-zinc-800 pt-1 text-xs">
              <span className="font-mono">{p.plan_id}</span><span>{p.n_files} files · {gb(p.bytes)}</span>
              <span className={p.status === "executed" ? "text-zinc-500" : "text-amber-300"}>{p.status}</span>
              {p.status === "pending" && <button onClick={() => approve(p.plan_id, p.bytes)} className="rounded border border-rose-700 px-2 py-0.5 text-rose-300">approve deletion</button>}
            </div>))}
          {msg && <div className="mt-2 text-[11px] text-zinc-300">{msg}</div>}
        </Card>
      </div>

      <Card title="Compressed archive by table (Parquet, ZSTD)">
        {(data.parquet_tables ?? []).length === 0 ? <Empty>No rotated partitions yet.</Empty> : (
          <table className="kqt"><thead><tr><th>Table</th><th>Hours</th><th>Rows</th><th>Parquet size</th><th>Bytes/row</th><th>Compression vs text</th><th>From</th><th>To</th></tr></thead>
            <tbody>{data.parquet_tables.map((t: any) => (
              <tr key={t.tbl}><td>{t.tbl}</td><td>{t.parts}</td><td>{Number(t.rows).toLocaleString()}</td><td>{gb(t.bytes, 3)}</td>
                <td>{t.rows ? (t.bytes / t.rows).toFixed(1) : "—"}</td><td>{t.compression_ratio ? `${t.compression_ratio}×` : "—"}</td>
                <td>{fmt.time(t.first_hour)}</td><td>{fmt.time(t.last_hour)}</td></tr>))}</tbody></table>)}
      </Card>
    </div>
  );
}
