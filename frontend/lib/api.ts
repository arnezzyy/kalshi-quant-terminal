export const ET = "America/New_York";

/** lightweight-charts receives UTC epoch seconds; these render its axis/crosshair in US Eastern. */
export const etChartLocalization = {
  timeFormatter: (t: number) => new Date(t * 1000).toLocaleString("en-US", { timeZone: ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }) + " ET",
};
export const etTickFormatter = (t: number, type: number) => {
  const d = new Date(t * 1000);
  if (type <= 2) return d.toLocaleDateString("en-US", { timeZone: ET, month: "short", day: "numeric" });
  return d.toLocaleTimeString("en-US", { timeZone: ET, hour: "numeric", minute: "2-digit", ...(type === 4 ? { second: "2-digit" } : {}) });
};

export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";
export const WS_URL = API.replace(/^http/, "ws") + "/ws";

export async function get<T = any>(path: string): Promise<T> {
  const r = await fetch(API + path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}

export async function post<T = any>(path: string, body: unknown): Promise<T> {
  const r = await fetch(API + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}

export const fmt = {
  num(x: any, d = 2) {
    if (x === null || x === undefined || x === "") return "—";
    const n = Number(x);
    return Number.isFinite(n) ? n.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }) : "—";
  },
  pct(x: any, d = 1) {
    if (x === null || x === undefined) return "—";
    return (Number(x) * 100).toFixed(d) + "%";
  },
  usd(x: any) {
    if (x === null || x === undefined) return "—";
    const n = Number(x);
    return (n < 0 ? "-$" : "$") + Math.abs(n).toFixed(2);
  },
  price(x: any) {
    if (x === null || x === undefined) return "—";
    return Number(x).toFixed(Number(x) * 100 % 1 === 0 ? 2 : 4);
  },
  secs(s: any) {
    if (s === null || s === undefined) return "—";
    s = Math.max(0, Math.floor(Number(s)));
    const m = Math.floor(s / 60), r = s % 60;
    return `${m}:${r.toString().padStart(2, "0")}`;
  },
  time(ms: any) {
    if (!ms) return "—";
    return new Date(Number(ms)).toLocaleTimeString("en-US", { timeZone: ET }) + " ET";
  },
  datetime(ms: any) {
    if (!ms) return "—";
    return new Date(Number(ms)).toLocaleString("en-US", { timeZone: ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }) + " ET";
  },
  hm(ms: any) {
    if (!ms) return "—";
    return new Date(Number(ms)).toLocaleTimeString("en-US", { timeZone: ET, hour: "numeric", minute: "2-digit" }) + " ET";
  },
};
