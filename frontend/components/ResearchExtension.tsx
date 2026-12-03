"use client";
import { usePoll } from "@/lib/useLive";
import { Card, Empty, Kv, Pill } from "@/components/ui";
import { fmt } from "@/lib/api";

const pct = (x: any, d = 1) => (x == null ? "—" : `${(x * 100).toFixed(d)}`);
const ciTxt = (c: any) => (!c || c.insufficient ? "insufficient" : `${pct(c.point)}¢ [${pct(c.lo)}, ${pct(c.hi)}] n=${c.n ?? "—"}`);

/** Stage 2 extension: hypothesis registry (drafts until approved), lockbox seal, X0 diagnosis evidence. */
export default function ResearchExtension() {
  const { data, error } = usePoll<any>("/api/research/hypotheses", 30000);
  if (error) return <Card title="Stage 2 extension — hypotheses"><Empty>{error}</Empty></Card>;
  if (!data) return null;
  const lb = data.lockbox;
  const dg = data.diagnosis;
  return (
    <div className="grid gap-3">
      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Historical lockbox (2026-10-24 → 11-23)" right={<Pill ok={lb.sealed}>{lb.sealed ? "SEALED" : "OPENED"}</Pill>}>
          <p className="text-[11px] text-zinc-400">{lb.sealed
            ? "Never evaluated. It can be opened exactly once (enforced in the database), only for frozen pre-registered hypotheses and only with your explicit approval."
            : `Opened ${fmt.datetime(lb.opened.ts_ms)} for run ${lb.opened.run_id}. It can never be evaluated again.`}</p>
          <Kv k="recorded attempts" v={lb.events.length} />
          <Kv k="nightly quote backfill" v={data.nightly_backfill?.last_run ? `${fmt.datetime(data.nightly_backfill.last_run * 1000)} · ${JSON.stringify(data.nightly_backfill.last_result)}` : "scheduled ~4:30 AM ET"} mono={false} />
          <p className="mt-1 text-[11px] text-amber-300/80">{data.note}</p>
        </Card>
        <Card title="Pre-registered hypotheses" className="lg:col-span-2">
          <div className="overflow-x-auto"><table className="kqt"><thead><tr><th>ID</th><th>Hypothesis</th><th>Status</th><th>Rev.</th><th>Data roles</th><th>Abandon if</th></tr></thead>
            <tbody>{data.hypotheses.map((h: any) => (
              <tr key={h.id}>
                <td className="font-mono">{h.id}</td>
                <td><div className="text-zinc-200">{h.title}</div><div className="max-w-[360px] text-[10px] text-zinc-500">{h.spec.rule}</div></td>
                <td><span className={`rounded px-1.5 py-0.5 text-[10px] uppercase ${h.status === "draft" ? "bg-zinc-700" : h.status === "abandoned" ? "bg-rose-900" : "bg-amber-800"}`}>{h.status}</span></td>
                <td>{h.revision}</td>
                <td className="text-[10px] text-zinc-400">{Object.entries(h.spec.data_roles ?? {}).map(([k, v]) => `${k}: ${v}`).join(" · ") || "—"}</td>
                <td className="max-w-[260px] text-[10px] text-zinc-400">{(h.spec.abandon_if ?? []).join("; ") || "—"}</td>
              </tr>))}</tbody></table></div>
          <p className="mt-1 text-[11px] text-zinc-500">All hypotheses are experimental. Drafts become frozen only after your approval (X2); every frozen revision counts toward the Holm / Hansen-SPA corrections. Nothing is promoted automatically.</p>
        </Card>
      </div>
      {dg && (
        <div className="grid gap-3 lg:grid-cols-3">
          <Card title={`X0 diagnosis — model weight vs market price (development data, ${dg.source})`}>
            <table className="kqt"><thead><tr><th>Asset</th><th>β fresh liquid (95% CI)</th><th>log-loss gain ×10⁻²</th><th>Stage 2 rule realized</th></tr></thead>
              <tbody>{Object.entries(dg.assets).map(([a, x]: any) => (
                <tr key={a}><td>{a}</td>
                  <td>{x.beta_fresh && !x.beta_fresh.insufficient ? `${x.beta_fresh.point.toFixed(2)} [${x.beta_fresh.lo.toFixed(2)}, ${x.beta_fresh.hi.toFixed(2)}]` : "—"}</td>
                  <td>{x.logloss_fresh && !x.logloss_fresh.insufficient ? `${(x.logloss_fresh.point * 100).toFixed(2)} [${(x.logloss_fresh.lo * 100).toFixed(2)}, ${(x.logloss_fresh.hi * 100).toFixed(2)}]` : "—"}</td>
                  <td>{ciTxt(x.selected?.realized)}</td></tr>))}</tbody></table>
            <p className="mt-1 text-[11px] text-zinc-500">β ≈ 0: the market already contains the model&apos;s information (BTC, ETH). β &gt; 0 with CI above 0: some incremental information (XRP, HYPE). Descriptive — data already seen in Stage 2.</p>
          </Card>
          <Card title="Where the Stage 2 rule lost (realized ¢/contract, development data)">
            {Object.entries(dg.assets).map(([a, x]: any) => (
              <div key={a} className="mb-1 text-[11px]">
                <b className="text-zinc-300">{a}</b>
                <span className="ml-2 text-zinc-400">by minutes to close: {(x.by_tau ?? []).map((b: any) => `${b.bucket}m ${pct(b.point)}`).join(" · ")}</span>
                <div className="pl-8 text-zinc-500">by spread: {(x.by_spread ?? []).map((b: any) => `${b.bucket} ${pct(b.point)}`).join(" · ")}</div>
              </div>
            ))}
          </Card>
          <Card title="Favourite–longshot at executable prices (model-free, spread ≤ 2¢, pooled)">
            <table className="kqt"><thead><tr><th>Ask</th><th>net ¢/contract (95% CI)</th></tr></thead>
              <tbody>{(dg.favourite_longshot ?? []).map((b: any) => (
                <tr key={b.bucket}><td>{b.bucket}</td><td className={b.hi < 0 ? "text-rose-300" : b.lo > 0 ? "text-emerald-300" : ""}>{ciTxt(b)}</td></tr>))}</tbody></table>
            <p className="mt-1 text-[11px] text-zinc-500">Buying below 70¢ at the ask loses significantly; favourites are only break-even — no taker edge.</p>
          </Card>
        </div>
      )}
    </div>
  );
}
