import { Suspense } from "react";
import ChartView from "./ChartView";

export default function Page() {
  return <Suspense fallback={<div className="text-xs text-zinc-500">loading…</div>}><ChartView /></Suspense>;
}
