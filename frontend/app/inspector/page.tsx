import { Suspense } from "react";
import InspectorView from "./InspectorView";

export default function Page() {
  return <Suspense fallback={<div className="text-xs text-zinc-500">loading…</div>}><InspectorView /></Suspense>;
}
