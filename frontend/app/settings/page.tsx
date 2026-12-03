"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { API, fmt, get, post } from "@/lib/api";
import { useLive } from "@/lib/useLive";
import { Card, Empty, Kv, Pill } from "@/components/ui";

async function put(path: string, body: unknown) {
  const r = await fetch(API + path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail ?? `${r.status}`);
  return j;
}
const CATS: [string, string][] = [["experimental", "Experimental paper-trade candidates"], ["watchlist", "Research watchlist (discrepancies)"],
  ["improved", "Material improvement of an alerted opportunity"], ["invalid", "Alerted opportunity no longer valid"],
  ["fills", "Paper fills"], ["rejects", "Paper rejections / cancels"], ["settlements", "Paper settlements"],
  ["market_moves", "Significant market moves"], ["news", "Important crypto / macro news"], ["feed", "API / WebSocket disconnections"],
  ["stale", "Stale market data"], ["risk", "Risk-limit breaches / emergency stop"], ["storage", "Storage warnings"]];
const IND: [string, string][] = [["sma", "SMA 5m"], ["ema", "EMA 15m"], ["vwap", "VWAP (ref)"], ["vol_bands", "±σ to close"],
  ["momentum", "momentum"], ["imbalance", "book imbalance"], ["signals", "signal markers"], ["news", "news/event markers"], ["paper", "paper fills"]];

export default function Settings() {
  const { status, browserAlerts, setBrowserAlerts, reloadSettings } = useLive();
  const [doc, setDoc] = useState<any>(null);
  const [s, setS] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [tok, setTok] = useState(""); const [chat, setChat] = useState(""); const [dwh, setDwh] = useState("");
  const [tgMsg, setTgMsg] = useState<string | null>(null);
  const load = () => get("/api/settings").then((d) => { setDoc(d); setS(JSON.parse(JSON.stringify(d.settings))); });
  useEffect(() => { load(); }, []);
  if (!doc || !s) return <Empty>Loading settings…</Empty>;
  const n = s.notifications;
  const set = (path: string[], v: any) => {
    const c = JSON.parse(JSON.stringify(s)); let o = c;
    for (const k of path.slice(0, -1)) o = o[k];
    o[path[path.length - 1]] = v; setS(c);
  };
  const save = async () => {
    try { const d = await put("/api/settings", s); setDoc(d); setS(JSON.parse(JSON.stringify(d.settings))); reloadSettings(); setMsg("Saved ✓ (persisted to data/settings.json)"); }
    catch (e: any) { setMsg(`Not saved: ${e.message}`); }
  };
  const tg = doc.secrets.telegram;
  const saveTg = async () => {
    try {
      const r = await post("/api/settings/telegram", { bot_token: tok || null, chat_id: chat || null });
      setDoc({ ...doc, secrets: { ...doc.secrets, telegram: r.telegram, discord: r.discord } }); setTok(""); setChat("");
      setTgMsg("Saved locally. The token is never displayed again.");
    } catch (e: any) { setTgMsg(`Failed: ${e.message}`); }
  };
  const detect = async () => {
    try {
      const r = await post("/api/settings/telegram/detect_chat", {});
      setDoc({ ...doc, secrets: r.secrets });
      setTgMsg(r.saved ? `Chat found and saved: ${r.chats[0].name ?? r.chats[0].id}` : r.chats.length > 1
        ? `Several chats found: ${r.chats.map((c: any) => `${c.name} (${c.id})`).join(", ")} — paste the right chat id above.` : r.hint);
    } catch (e: any) { setTgMsg(`Failed: ${e.message}`); }
  };
  const test = async (channels: string[]) => {
    try {
      const r = await post("/api/notifications/test", { channels });
      setTgMsg(Object.entries(r.results).map(([k, v]: any) => `${k}: ${v.ok ? "delivered ✓" : `failed (${v.error ?? v.status})`}`).join(" · "));
    } catch (e: any) { setTgMsg(`Test failed: ${e.message}`); }
  };
  const saveDiscord = async () => {
    try { const r = await post("/api/settings/discord", { webhook_url: dwh }); setDoc({ ...doc, secrets: r }); setDwh(""); setTgMsg("Discord webhook saved locally."); }
    catch (e: any) { setTgMsg(`Discord: ${e.message}`); }
  };
  const inp = "rounded bg-zinc-800 px-2 py-1 text-xs";
  const P = doc.presets;
  return (
    <div className="grid gap-3">
      <div className="flex items-center gap-3">
        <h1 className="text-sm font-semibold text-zinc-200">Settings</h1>
        <button onClick={save} className="rounded bg-emerald-700 px-3 py-1 text-xs font-semibold text-white hover:bg-emerald-600">Save settings</button>
        {msg && <span className="text-xs text-zinc-300">{msg}</span>}
        <span className="ml-auto text-[11px] text-zinc-500">Settings filter alerts and displays only — they cannot loosen the decision engine, risk manager or storage guard. Real-money trading stays disabled.</span>
      </div>

      <div className="grid gap-3 xl:grid-cols-2">
        <Card title="Telegram (preferred mobile channel)" right={<Pill ok={tg.configured}>{tg.configured ? `configured (${tg.source})` : "not configured"}</Pill>}>
          <ol className="mb-2 list-decimal pl-5 text-[11px] leading-relaxed text-zinc-400">
            <li>In Telegram, open <b>@BotFather</b>, send <code>/newbot</code>, and copy the bot token it gives you.</li>
            <li>Paste the token below and press <b>Save</b>. It is stored only on this Mac in <code>data/secrets.json</code> (mode 600) and is never shown again or sent to the browser.</li>
            <li>Open your new bot in Telegram and press <b>Start</b> (or send any message).</li>
            <li>Press <b>Detect my chat</b>, then <b>Send test</b>.</li>
          </ol>
          <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
            <input className={inp} type="password" autoComplete="off" placeholder={tg.token_set ? `token set (${tg.token_hint}) — paste to replace` : "bot token (123456:ABC…)"} value={tok} onChange={(e) => setTok(e.target.value)} />
            <input className={inp} autoComplete="off" placeholder={tg.chat_id_set ? `chat id set (${tg.chat_id_hint})` : "chat id (or use Detect)"} value={chat} onChange={(e) => setChat(e.target.value)} />
            <button onClick={saveTg} className="rounded bg-zinc-700 px-2 py-1 text-xs hover:bg-zinc-600">Save</button>
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <button onClick={detect} disabled={!tg.token_set} className="rounded bg-zinc-700 px-2 py-1 text-xs disabled:opacity-40">Detect my chat</button>
            <button onClick={() => test(["telegram"])} disabled={!tg.configured} className="rounded bg-sky-800 px-2 py-1 text-xs disabled:opacity-40">Send test to Telegram</button>
            <button onClick={() => test(["inapp", "telegram", "discord"])} className="rounded bg-zinc-700 px-2 py-1 text-xs">Test all channels</button>
            <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={n.channels.telegram} onChange={(e) => set(["notifications", "channels", "telegram"], e.target.checked)} /> deliver alerts to Telegram</label>
          </div>
          {tgMsg && <div className="mt-2 text-xs text-zinc-200">{tgMsg}</div>}
          <Kv k="sent / errors" v={`${status?.notifications?.telegram_sent ?? 0} / ${status?.notifications?.telegram_errors ?? 0}`} />
          {status?.notifications?.last_error && <Kv k="last error" v={status.notifications.last_error} mono={false} />}
          <div className="mt-2 rounded border border-zinc-800 p-2 text-[11px] text-zinc-400">
            <b className="text-zinc-300">Phone commands</b> (send to your bot; only your chat is obeyed):{" "}
            <code>/top</code> opportunities · <code>/why TICKER</code> · <code>/status</code> · <code>/alerts</code> · <code>/sensitivity balanced</code> · <code>/frequency normal</code> ·{" "}
            <code>/watchlist on|off</code> · <code>/mute 60</code> · <code>/unmute</code> · <code>/help</code>.
            They change alert filtering only — never trading or risk rules.
            <div className="mt-1">Bot: {status?.telegram_bot?.polling ? "listening ✓" : "not polling"} · commands handled {status?.telegram_bot?.commands_handled ?? 0}{status?.telegram_bot?.last_error ? ` · last error ${status.telegram_bot.last_error}` : ""}</div>
            {Number(n.muted_until) > Number(status?.ts ?? 0) && <div className="mt-1 text-amber-300">Muted until {fmt.time(Number(n.muted_until) * 1000)} — <button className="underline" onClick={async () => { await put("/api/settings", { notifications: { muted_until: 0 } }); load(); }}>unmute</button></div>}
          </div>
          <p className="mt-2 text-[11px] text-amber-300/80">Alerts are generated by the backend, so Telegram keeps working with the browser closed — but not while this Mac is asleep, offline, or the backend is stopped.</p>
        </Card>

        <Card title="Browser, in-app & Discord">
          <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={browserAlerts} onChange={(e) => setBrowserAlerts(e.target.checked)} /> desktop notifications in this browser (asks for permission)</label>
          <label className="mt-1 flex items-center gap-2 text-xs"><input type="checkbox" checked={n.channels.browser} onChange={(e) => set(["notifications", "channels", "browser"], e.target.checked)} /> allow browser desktop notifications (all devices)</label>
          <p className="mt-1 text-[11px] text-zinc-500">Every alert is always recorded in the in-app <Link className="text-sky-300" href="/alerts">alert center</Link>. Desktop notifications appear only while a dashboard tab is open.</p>
          <div className="mt-3 border-t border-zinc-800 pt-2">
            <div className="mb-1 flex items-center gap-2 text-xs">Discord webhook (optional) <Pill ok={doc.secrets.discord.configured}>{doc.secrets.discord.configured ? `set (${doc.secrets.discord.webhook_hint})` : "not set"}</Pill></div>
            <div className="flex gap-2">
              <input className={`${inp} flex-1`} type="password" autoComplete="off" placeholder="https://discord.com/api/webhooks/… (empty + Save clears)" value={dwh} onChange={(e) => setDwh(e.target.value)} />
              <button onClick={saveDiscord} className="rounded bg-zinc-700 px-2 py-1 text-xs">Save</button>
              <button onClick={() => test(["discord"])} disabled={!doc.secrets.discord.configured} className="rounded bg-zinc-700 px-2 py-1 text-xs disabled:opacity-40">Test</button>
            </div>
            <label className="mt-1 flex items-center gap-1 text-xs"><input type="checkbox" checked={n.channels.discord} onChange={(e) => set(["notifications", "channels", "discord"], e.target.checked)} /> deliver alerts to Discord</label>
          </div>
          <div className="mt-3 border-t border-zinc-800 pt-2">
            <Kv k="dashboard URL used in alert links" v={<input className={inp} value={s.dashboard_url} onChange={(e) => set(["dashboard_url"], e.target.value)} />} />
          </div>
        </Card>
      </div>

      <div className="grid gap-3 xl:grid-cols-2">
        <Card title="Alert sensitivity (filters notifications only)">
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
            {Object.entries(P).map(([k, v]: any) => (
              <label key={k} className={`cursor-pointer rounded border p-2 text-[11px] ${n.sensitivity === k ? "border-emerald-600 bg-emerald-950/30" : "border-zinc-800"}`}>
                <div className="mb-1 flex items-center gap-1 text-xs font-semibold capitalize"><input type="radio" checked={n.sensitivity === k} onChange={() => set(["notifications", "sensitivity"], k)} />{k}</div>
                <div>cons. EV ≥ {(v.min_cons_ev * 100).toFixed(0)}¢/contract</div><div>≥ {v.min_secs_to_close / 60} min to close</div>
                <div>spread ≤ {(v.max_spread * 100).toFixed(0)}¢ · depth ≥ {v.min_depth}</div><div>uncertainty ≤ {(v.max_uncertainty * 100).toFixed(0)}%</div>
                {v.watchlist_min_gap < 1 ? <div>watchlist gap ≥ {(v.watchlist_min_gap * 100).toFixed(0)} pts</div> : <div>no watchlist pushes</div>}
                {v.min_confidence && v.min_confidence !== "INSUFFICIENT DATA" && <div>confidence ≥ {v.min_confidence}</div>}
                {v.require_asset_evidence && <div>only assets with out-of-sample evidence (XRP, HYPE today)</div>}
                {v.max_book_age_s && <div>quotes ≤ {v.max_book_age_s}s old</div>}
                {(v.block_news || v.block_volatile || v.block_contrary_flow) && <div>blocks: {[v.block_news && "news risk", v.block_volatile && "volatile regime", v.block_contrary_flow && "contrary flow"].filter(Boolean).join(", ")}</div>}<div className="text-amber-300/80">suppresses: {v.block_cautions.join(", ")}</div>
              </label>
            ))}
          </div>
          <p className="mt-2 text-[11px] text-zinc-500">Experimental alerts additionally require the decision engine to say TRADE (fees, executable depth, uncertainty margin, risk limits, fresh official data). No preset can create a trade the engine rejects.</p>
        </Card>
        <Card title="Alert categories — dashboard (left) · push to Telegram (right)">
          <div className="grid gap-1">
            {CATS.map(([k, l]) => (
              <div key={k} className="grid grid-cols-[1fr_auto] items-center gap-2 text-xs">
                <label className="flex items-center gap-2"><input type="checkbox" checked={!!n.categories[k]} onChange={(e) => set(["notifications", "categories", k], e.target.checked)} />{l}</label>
                <label className="flex items-center gap-1 text-[11px] text-sky-300" title="also push this category to Telegram">
                  <input type="checkbox" checked={!!(n.telegram_categories ?? {})[k]} onChange={(e) => set(["notifications", "telegram_categories", k], e.target.checked)} />Telegram
                </label>
              </div>
            ))}
          </div>
          <label className="mt-2 flex items-center gap-2 text-xs"><input type="checkbox" checked={!!n.telegram_critical} onChange={(e) => set(["notifications", "telegram_critical"], e.target.checked)} /> always push CRITICAL warnings (e.g. emergency stop) to Telegram</label>
          <p className="mt-1 text-[11px] text-zinc-500">Default: only top opportunities are pushed to Telegram; everything else (news, price moves, fills, warnings) stays in the dashboard alert center. Every screened candidate — sent or rejected, with the reason — is recorded for research.</p>
        </Card>
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        <Card title="Spam controls">
          <div className="mb-2 flex items-center gap-2 text-xs">frequency:
            {([["low", 30, 4], ["normal", 15, 12], ["high", 5, 30]] as const).map(([k, cd, lim]) => (
              <button key={k} onClick={() => setS({ ...s, notifications: { ...n, cooldown_min: cd, hourly_limit: lim } })}
                className={`rounded px-2 py-0.5 ${n.cooldown_min === cd && n.hourly_limit === lim ? "bg-emerald-700" : "bg-zinc-800"}`}>{k} ({cd} min · {lim}/h)</button>))}
          </div>
          <Kv k="per-contract cooldown (min)" v={<input className={`${inp} w-20`} type="number" value={n.cooldown_min} onChange={(e) => set(["notifications", "cooldown_min"], Number(e.target.value))} />} />
          <Kv k="material improvement (¢ edge)" v={<input className={`${inp} w-20`} type="number" step="0.5" value={n.material_ev_cents} onChange={(e) => set(["notifications", "material_ev_cents"], Number(e.target.value))} />} />
          <Kv k="max opportunity alerts / hour" v={<input className={`${inp} w-20`} type="number" value={n.hourly_limit} onChange={(e) => set(["notifications", "hourly_limit"], Number(e.target.value))} />} />
          <Kv k="confirm before first alert (s)" v={<input className={`${inp} w-20`} type="number" value={n.confirm_s} onChange={(e) => set(["notifications", "confirm_s"], Number(e.target.value))} />} />
          <Kv k="grace before 'no longer valid' (s)" v={<input className={`${inp} w-20`} type="number" value={n.invalid_grace_s} onChange={(e) => set(["notifications", "invalid_grace_s"], Number(e.target.value))} />} />
          <Kv k="market-move alert threshold (σ, 5 min)" v={<input className={`${inp} w-20`} type="number" step="0.5" value={n.market_move_sigma} onChange={(e) => set(["notifications", "market_move_sigma"], Number(e.target.value))} />} />
          <label className="mt-1 flex items-center gap-2 text-xs"><input type="checkbox" checked={n.group_by_event} onChange={(e) => set(["notifications", "group_by_event"], e.target.checked)} /> group strikes of the same event into one alert</label>
          <p className="mt-1 text-[11px] text-zinc-500">Duplicates are suppressed; a signal must persist before it is alerted and stay invalid before a retraction; re-qualifying within the cooldown is silent; alerts expire at contract close; an unchanged contract is never re-sent.</p>
        </Card>
        <Card title="Quiet hours (local time)">
          <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={n.quiet_hours.enabled} onChange={(e) => set(["notifications", "quiet_hours", "enabled"], e.target.checked)} /> enabled</label>
          <div className="mt-1 flex items-center gap-2 text-xs">from <input className={inp} type="time" value={n.quiet_hours.start} onChange={(e) => set(["notifications", "quiet_hours", "start"], e.target.value)} />
            to <input className={inp} type="time" value={n.quiet_hours.end} onChange={(e) => set(["notifications", "quiet_hours", "end"], e.target.value)} /></div>
          <label className="mt-1 flex items-center gap-2 text-xs"><input type="checkbox" checked={n.quiet_hours.allow_critical} onChange={(e) => set(["notifications", "quiet_hours", "allow_critical"], e.target.checked)} /> still send critical alerts (e.g. emergency stop)</label>
          <p className="mt-1 text-[11px] text-zinc-500">During quiet hours alerts are kept in the alert center only.</p>
        </Card>
        <Card title="Monitored assets">
          <div className="flex flex-wrap gap-3">
            {["BTC", "ETH", "SOL", "XRP", "HYPE"].map((a) => (
              <label key={a} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={s.monitored_assets.includes(a)} onChange={(e) => set(["monitored_assets"], e.target.checked ? [...s.monitored_assets, a] : s.monitored_assets.filter((x: string) => x !== a))} />{a}</label>
            ))}
          </div>
          <p className="mt-1 text-[11px] text-zinc-500">Controls which assets generate opportunity alerts. All five are still analysed and recorded.</p>
        </Card>
      </div>

      <div className="grid gap-3 xl:grid-cols-3">
        <Card title="Chart defaults">
          <div className="flex items-center gap-2 text-xs">timeframe
            <select className={inp} value={s.chart.timeframe} onChange={(e) => set(["chart", "timeframe"], e.target.value)}>{["15m", "1h", "3h"].map((x) => <option key={x}>{x}</option>)}</select>
            resolution <select className={inp} value={s.chart.resolution} onChange={(e) => set(["chart", "resolution"], e.target.value)}><option value="1s">1s line</option><option value="1m">1m candles</option></select>
          </div>
          <div className="mt-2 grid grid-cols-2 gap-1">{IND.map(([k, l]) => <label key={k} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={!!s.chart.indicators[k]} onChange={(e) => set(["chart", "indicators", k], e.target.checked)} />{l}</label>)}</div>
        </Card>
        <Card title="A-1.1 baseline paper trading">
          <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={s.paper.auto_trade} onChange={(e) => set(["paper", "auto_trade"], e.target.checked)} /> automatic paper entries (A-1.1 control)</label>
          <p className="mt-1 text-[11px] text-zinc-500">When off, A-1.1 still produces forecasts and decisions; would-be entries are recorded for research (strategy <code>A1.1_paused_entry</code>) but no paper orders are placed. Manual paper trades from the Inspector still pass all engine and risk gates.</p>
          <Kv k="status" v={status?.paper_auto_trade ? "ON" : `PAUSED · ${status?.paper_paused_entries_recorded ?? 0} would-be entries recorded`} mono={false} />
        </Card>
        <Card title="Paper-trading risk limits">
          <Kv k={`daily loss limit ($, 1–${doc.paper_capital}; now $${Number(doc.paper_daily_loss_cap).toFixed(0)})`}
            v={<input className={`${inp} w-24`} type="number" min={1} max={Number(doc.paper_capital)} placeholder={doc.paper_risk_caps.daily_loss_usd} value={s.paper_risk?.daily_loss_usd ?? ""} onChange={(e) => set(["paper_risk", "daily_loss_usd"], e.target.value)} />} />
          <p className="mb-2 text-[11px] text-zinc-500">Blocks new <b>simulated</b> entries once today&apos;s realized paper loss reaches it (the paper day rolls over at midnight UTC — 7 PM ET in winter, 8 PM ET in summer). Adjustable up or down; empty = default ${doc.paper_risk_caps.daily_loss_usd}. Alerts are never affected.</p>
          {(["per_position_usd", "event_usd"] as const).map((k) => (
            <Kv key={k} k={`${k.replace(/_/g, " ")} (cap $${doc.paper_risk_caps[k]}, now $${doc.paper_risk_effective[k]})`}
              v={<input className={`${inp} w-20`} type="number" placeholder={doc.paper_risk_caps[k]} value={s.paper_risk?.[k] ?? ""} onChange={(e) => set(["paper_risk", k], e.target.value)} />} />
          ))}
          <p className="mt-1 text-[11px] text-zinc-500">Per-position and per-event caps are tighten-only (values above the .env caps are clamped). Changes apply to the paper engine immediately and are audit-logged.</p>
        </Card>
        <Card title="Display, storage & recording">
          <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={s.display.compact_tables} onChange={(e) => set(["display", "compact_tables"], e.target.checked)} /> compact tables</label>
          <div className="mt-2 border-t border-zinc-800 pt-2">
            <Kv k="storage state" v={status?.storage ? `${status.storage.state} · ${status.storage.archive_gb}/6 GB · ${status.storage.free_gb} GB free` : "—"} />
            <Kv k="recording mode" v="REDUCED (approval required to change)" mono={false} />
            <Link className="text-xs text-sky-300" href="/storage">Storage controls (pause/resume, retention approvals) →</Link>
          </div>
        </Card>
      </div>
    </div>
  );
}
