"use client";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { WS_URL, get } from "./api";

type Live = {
  settings: any | null;
  reloadSettings: () => void;
  status: any | null;
  opportunities: any[];
  notifications: any[];
  connected: boolean;
  browserAlerts: boolean;
  setBrowserAlerts: (v: boolean) => void;
};

const Ctx = createContext<Live>({
  settings: null, reloadSettings: () => {},
  status: null, opportunities: [], notifications: [], connected: false,
  browserAlerts: false, setBrowserAlerts: () => {},
});

export function LiveProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<any>(null);
  const [opps, setOpps] = useState<any[]>([]);
  const [notes, setNotes] = useState<any[]>([]);
  const [connected, setConnected] = useState(false);
  const [browserAlerts, setBA] = useState(false);
  const alertsRef = useRef(false);
  const [settings, setSettings] = useState<any>(null);
  const settingsRef = useRef<any>(null);
  const reloadSettings = () => get("/api/settings").then((s) => { setSettings(s); settingsRef.current = s; }).catch(() => {});

  useEffect(() => {
    const saved = typeof window !== "undefined" && localStorage.getItem("kqt.browserAlerts") === "1";
    setBA(saved);
    alertsRef.current = saved;
    get("/api/notifications").then(setNotes).catch(() => {});
    reloadSettings();
    let ws: WebSocket | null = null;
    let stop = false;
    let retry: any;
    const connect = () => {
      ws = new WebSocket(WS_URL);
      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        if (!stop) retry = setTimeout(connect, 2000);
      };
      ws.onmessage = (ev) => {
        const m = JSON.parse(ev.data);
        if (m.type === "tick") {
          setStatus(m.status);
          setOpps(m.opportunities ?? []);
        } else if (m.type === "notification") {
          const n = m.notification;
          setNotes((prev) => [n, ...prev].slice(0, 300));
          const browserOn = settingsRef.current?.settings?.notifications?.channels?.browser !== false;
          const quiet = String(n.data?.routing_note ?? "").startsWith("quiet");
          if (alertsRef.current && browserOn && !quiet && "Notification" in window && Notification.permission === "granted") {
            const dn = new Notification(n.title, { body: n.body, tag: n.dedupe_key });
            const link = n.data?.link;
            if (link) dn.onclick = () => { window.focus(); window.location.href = link.replace(/^https?:\/\/[^/]+/, ""); };
          }
        }
      };
    };
    connect();
    return () => {
      stop = true;
      clearTimeout(retry);
      ws?.close();
    };
  }, []);

  const setBrowserAlerts = async (v: boolean) => {
    if (v && "Notification" in window && Notification.permission !== "granted") {
      const p = await Notification.requestPermission();
      if (p !== "granted") v = false;
    }
    alertsRef.current = v;
    setBA(v);
    localStorage.setItem("kqt.browserAlerts", v ? "1" : "0");
  };

  return (
    <Ctx.Provider value={{ settings, reloadSettings, status, opportunities: opps, notifications: notes, connected, browserAlerts, setBrowserAlerts }}>
      {children}
    </Ctx.Provider>
  );
}

export const useLive = () => useContext(Ctx);

export function usePoll<T = any>(path: string | null, ms = 3000): { data: T | null; error: string | null; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    const load = () =>
      get<T>(path).then((d) => { if (alive) { setData(d); setError(null); } }).catch((e) => alive && setError(String(e)));
    load();
    const id = setInterval(load, ms);
    return () => { alive = false; clearInterval(id); };
  }, [path, ms, n]);
  return { data, error, reload: () => setN((x) => x + 1) };
}
