"use client";
import { usePoll } from "@/lib/useLive";
import { Card, Empty, Kv } from "@/components/ui";

export default function Backtest() {
  const { data } = usePoll<any>("/api/integrity", 30000);
  return (
    <div className="grid gap-3">
      <div className="rounded border border-sky-800 bg-sky-950/40 p-3 text-xs text-sky-200">
        <b>Backtesting lab — Stage 2.</b> Historical replay, walk-forward evaluation, calibration (Brier, log loss, reliability), model comparison and
        acceptance criteria are implemented in Stage 2 after your approval. Stage 1 is archiving the <b>real</b> market data those
        studies need, starting now. No simulated or example results are shown here.
      </div>
      <Card title="Historical archive (real data collected so far)">
        {!data ? <Empty>Loading…</Empty> : (
          <div className="grid gap-4 md:grid-cols-2">
            <div>{Object.entries(data.tables).map(([k, v]: any) => <Kv key={k} k={k} v={Number(v).toLocaleString()} />)}</div>
            <div>{data.checks.map((c: any) => <Kv key={c.name} k={c.name} v={JSON.stringify(c.result)} />)}</div>
          </div>
        )}
      </Card>
    </div>
  );
}
