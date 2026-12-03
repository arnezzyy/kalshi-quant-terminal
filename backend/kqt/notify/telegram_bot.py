"""Telegram command bot: review opportunities and manage ALERT settings from your phone.

Security model
- Commands are accepted ONLY from the configured chat id; anything else is ignored (recorded only as a 'seen chat' so the
  dashboard's "Detect my chat" works). Every command is written to the audit log.
- The bot cannot place, size or approve trades, change risk limits, touch storage, or enable real-money trading. It can
  only read status/opportunities and change alert filtering (sensitivity, watchlist alerts, mute).
- Long-polling (getUpdates) — no inbound port is opened on this Mac.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

import httpx

from ..timefmt import et_hm, et_time

log = logging.getLogger("kqt.telegram")
HELP = ("<b>Kalshi Quant Terminal</b> (paper/research only — real-money trading is disabled)\n"
        "/best — the single strongest contract passing ALL current filters (or nothing)\n"
        "/top — most interesting contracts (side, entry, edge, confidence, Kalshi link)\n"
        "/why TICKER — full explanation for one contract\n"
        "/status — scanner, notifications, paper execution, loss limit, research validation\n"
        "/alerts — last 8 alerts\n"
        "/confidence — how signal confidence is determined\n"
        "/sensitivity [strict|conservative|balanced|exploratory]\n"
        "/frequency [low|normal|high] — how often opportunity alerts may arrive\n"
        "/watchlist on|off — research-watchlist alerts\n"
        "/mute [minutes] — Telegram silence (default 60) · /unmute\n"
        "/help")
CONFIDENCE_HELP = (
    "<b>Signal confidence ≠ win probability</b>\n"
    "<b>Model win probability</b> = the model's estimate that the contract pays out.\n"
    "<b>Signal confidence</b> = how reliable the evidence behind the trade setup is.\n\n"
    "Points: model uncertainty (≤2%: +2, ≤5%: +1, >10%: −1) · ensemble agreement (±1) · data freshness "
    "(+1 / −2) · spread (≤2¢ +1, ≥5¢ −1) · liquidity (±1) · conservative margin ≥3¢ (+1) · news, volatile regime, "
    "contrary order flow, longshot entry, ≤10 min to close (−1 each).\n"
    "HIGH ≥ 5 · MEDIUM 2–4 · LOW ≤ 1.\n\n"
    "<b>Capped by out-of-sample evidence</b> for the asset: no information beyond Kalshi's price "
    "(BTC, ETH, SOL today) → at most LOW; some information but no positive realized edge (XRP, HYPE today) → at most "
    "MEDIUM; no record → INSUFFICIENT DATA.\n\n"
    "No strategy has passed statistical validation, so every alert is <b>EXPERIMENTAL — UNVALIDATED</b>. "
    "Strict mode only pushes MEDIUM-or-better candidates on assets with out-of-sample evidence. It is not a "
    "probability of profit.")

FREQUENCY = {"low": (30, 4), "normal": (15, 12), "high": (5, 30)}      # (cooldown min, max alerts per hour)


def _h(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class TelegramBot:
    def __init__(self, term):
        self.t = term
        self.client = httpx.AsyncClient(timeout=40)
        self.offset: int | None = None
        self.seen_chats: dict[str, dict] = {}
        self.commands = 0
        self.ignored = 0
        self.last_error: str | None = None
        self.polling = False

    def public(self) -> dict:
        return {"polling": self.polling, "commands_handled": self.commands, "ignored_messages": self.ignored,
                "last_error": self.last_error}

    async def run(self) -> None:
        backoff = 5
        while True:
            token = self.t.store.secret("telegram_bot_token")
            if not token:
                self.polling = False
                await asyncio.sleep(10)
                continue
            try:
                params = {"timeout": 25, "allowed_updates": '["message"]'}
                if self.offset is not None:
                    params["offset"] = self.offset
                r = await self.client.get(f"https://api.telegram.org/bot{token}/getUpdates", params=params)
                if r.status_code != 200:
                    self.polling = False
                    self.last_error = f"getUpdates HTTP {r.status_code}"
                    await asyncio.sleep(min(300, backoff))
                    backoff *= 2
                    continue
                self.polling, backoff, self.last_error = True, 5, None
                for u in r.json().get("result", []):
                    self.offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    if msg:
                        await self.handle(token, msg)
            except Exception as e:  # noqa: BLE001
                self.polling = False
                self.last_error = type(e).__name__
                await asyncio.sleep(min(300, backoff))
                backoff *= 2

    async def handle(self, token: str, msg: dict) -> None:
        chat = msg.get("chat") or {}
        cid = str(chat.get("id", ""))
        self.seen_chats[cid] = {"id": chat.get("id"), "type": chat.get("type"),
                                "name": chat.get("title") or chat.get("username") or chat.get("first_name")}
        if not cid or cid != str(self.t.store.secret("telegram_chat_id")):
            self.ignored += 1
            return
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            await self.reply(token, cid, "Send /help for commands.")
            return
        parts = text.split()
        cmd, args = parts[0].split("@")[0].lower(), parts[1:]
        self.commands += 1
        self.t.archiver.put("audit_log", {"ts_ms": int(time.time() * 1000), "kind": "telegram_command",
                                          "data": {"cmd": cmd, "args": args[:3]}})
        try:
            out = self.dispatch(cmd, args)
        except Exception as e:  # noqa: BLE001
            out = f"Error: {_h(repr(e)[:200])}"
        await self.reply(token, cid, out)

    async def reply(self, token: str, cid: str, text: str) -> None:
        try:
            await self.client.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                   json={"chat_id": cid, "text": text[:4000], "parse_mode": "HTML",
                                         "disable_web_page_preview": True})
        except Exception as e:  # noqa: BLE001
            self.last_error = f"reply {type(e).__name__}"

    # ------------------------------------------------------------------ commands (pure: return HTML text)
    def dispatch(self, cmd: str, args: list[str]) -> str:
        t = self.t
        if cmd in ("/start", "/help"):
            return HELP
        if cmd == "/status":
            return self.status_text()
        if cmd == "/best":
            return self.best_text()
        if cmd == "/confidence":
            return CONFIDENCE_HELP
        if cmd == "/top":
            return self.top_text()
        if cmd == "/why":
            return self.why_text(args[0] if args else "")
        if cmd == "/frequency":
            n = t.store.data["notifications"]
            if not args or args[0].lower() not in FREQUENCY:
                return (f"Alert frequency: cooldown {n['cooldown_min']} min per contract, at most {n['hourly_limit']} "
                        "alerts/hour. Use /frequency low (30 min, 4/h) · normal (15 min, 12/h) · high (5 min, 30/h).")
            cd, lim = FREQUENCY[args[0].lower()]
            t.store.update({"notifications": {"cooldown_min": cd, "hourly_limit": lim}})
            return f"Alert frequency <b>{args[0].lower()}</b>: {cd}-min cooldown per contract, max {lim} alerts/hour."
        if cmd == "/alerts":
            rows = [n for n in list(t.notifier.recent) if n.kind != "test"][:8]
            if not rows:
                return "No alerts yet."
            return "<b>Last alerts</b>\n" + "\n".join(
                f"{et_hm(n.ts_ms / 1000)} {_h(n.title)}" for n in rows) + "\n(times ET)"
        if cmd == "/sensitivity":
            from ..settings_store import PRESETS
            if not args:
                cur = t.store.data["notifications"]["sensitivity"]
                p = PRESETS[cur]
                return (f"Sensitivity: <b>{cur}</b> (edge ≥ {p['min_cons_ev']*100:.0f}¢, spread ≤ {p['max_spread']*100:.0f}¢, "
                        f"≥ {p['min_secs_to_close']//60} min to close, depth ≥ {p['min_depth']}).\n"
                        "Change: /sensitivity conservative|balanced|exploratory\nFilters alerts only — never trading rules.")
            v = args[0].lower()
            if v not in PRESETS:
                return "Use conservative, balanced or exploratory."
            t.store.update({"notifications": {"sensitivity": v}})
            return f"Alert sensitivity set to <b>{v}</b>. (Alert filtering only; trading safeguards unchanged.)"
        if cmd == "/watchlist":
            if not args or args[0].lower() not in ("on", "off"):
                on = t.store.data["notifications"]["categories"].get("watchlist")
                return f"Research-watchlist alerts are <b>{'on' if on else 'off'}</b>. Use /watchlist on|off."
            on = args[0].lower() == "on"
            t.store.update({"notifications": {"categories": {"watchlist": on}}})
            return f"Research-watchlist alerts <b>{'on' if on else 'off'}</b> (discrepancies, not executable value)."
        if cmd == "/mute":
            mins = 60
            if args:
                try:
                    mins = max(1, min(24 * 60, int(args[0])))
                except ValueError:
                    return "Usage: /mute 90 (minutes)"
            until = time.time() + mins * 60
            t.store.update({"notifications": {"muted_until": until}})
            return f"Telegram alerts muted until {et_time(until)} (critical alerts still sent). /unmute to resume."
        if cmd == "/unmute":
            t.store.update({"notifications": {"muted_until": 0}})
            return "Telegram alerts resumed."
        return "Unknown command. /help"

    def status_text(self) -> str:
        t = self.t
        s = t.status()
        h = s["health"]
        ex = s.get("exchange") or {}
        n = s["notifications"]
        cfg = t.store.data["notifications"]
        muted = float(cfg.get("muted_until") or 0)
        feeds = " · ".join(f"{k.replace('_', ' ')} {'✅' if v['ok'] else '❌'}" for k, v in h.items())
        rt = float(t.paper.realized_today())
        cap = float(t.risk.limits.daily_loss_cap)
        lockbox = "sealed"
        try:
            lockbox = "sealed" if t.hypotheses.lockbox_state()["sealed"] else "opened"
        except Exception:  # noqa: BLE001
            pass
        lines = [
            "<b>MARKET SCANNER</b>",
            f"{'running' if s['discovery'].get('live_markets') else 'idle'} · {s['discovery'].get('live_markets', 0)} live contracts · "
            f"cycle {round(s.get('signal_cycle_ms') or 0)} ms",
            f"Kalshi: {'CLOSED — ' + _h(ex.get('note')) if ex.get('trading_active') is False else 'open'}",
            feeds,
            f"Signals: {s['tiers'].get('EXPERIMENTAL', 0)} experimental · {s['tiers'].get('WATCHLIST', 0)} watchlist · "
            f"{s['tiers'].get('VALIDATED', 0)} validated",
            "",
            "<b>NOTIFICATIONS</b>",
            f"active · sensitivity {n['sensitivity']} · cooldown {cfg['cooldown_min']} min · max {cfg['hourly_limit']}/h · "
            f"watchlist {'on' if cfg['categories'].get('watchlist') else 'off'}"
            + (f" · muted until {et_time(muted)}" if muted > time.time() else ""),
            "Alerts continue regardless of the paper account's status.",
            "",
            "<b>PAPER EXECUTION</b> (simulated)",
            f"automatic entries {'ON' if s['paper_auto_trade'] else 'PAUSED'} · "
            f"{s['paper']['settled_positions']} settled · realized ${float(s['paper']['realized_pnl']):,.2f} · "
            f"{s['paper']['open_positions']} open",
            "",
            "<b>DAILY LOSS LIMIT</b>",
            (f"REACHED — {_h(s['paper_blocked'])}. New paper orders blocked; analysis &amp; alerts continue."
             if s.get("paper_blocked") else f"OK — today {('−$' if rt < 0 else '$')}{abs(rt):,.2f} of ${cap:,.0f} limit"),
            "",
            "<b>RESEARCH VALIDATION</b>",
            f"0 strategies validated (Stage 2: 0/15) · all signals EXPERIMENTAL · lockbox {lockbox}",
            "",
            "Real-money trading: DISABLED",
        ]
        return "\n".join(lines)

    def top_text(self, n: int = 6) -> str:
        t = self.t
        now = time.time()
        rows = []
        for tk, c in t.classes.items():
            if c.get("tier") not in ("VALIDATED", "EXPERIMENTAL", "WATCHLIST"):
                continue
            m = t.markets.get(tk)
            if m is None or not m.close_ts or m.close_ts <= now:
                continue
            d = t.signal_detail(tk, now)
            if d:
                rows.append(d)
        order = {"VALIDATED": 0, "EXPERIMENTAL": 1, "WATCHLIST": 2}
        rows.sort(key=lambda x: (order[x["tier"]], -(x.get("cons_ev") or 0), -abs(x.get("gap") or 0)))
        if not rows:
            return "NO TRADE — nothing currently clears the filters, and no large model–market discrepancy is open."
        out = [f"<b>Top {min(n, len(rows))} of {len(rows)}</b> · unvalidated · paper/research only"]
        for x in rows[:n]:
            side = (x.get("side") or "").upper()
            exe = x["tier"] in ("EXPERIMENTAL", "VALIDATED")
            edge = (f"edge {x['cons_ev']*100:+.1f}¢ (cons.)" if exe and x.get("cons_ev") is not None else "NOT EXECUTABLE")
            price = f"${x['price']:.2f}" if x.get("price") is not None else "—"
            mp = "—" if x.get("model_p_side") is None else f"{x['model_p_side']*100:.0f}%"
            mk = "—" if x.get("market_p_side") is None else f"{x['market_p_side']*100:.0f}%"
            link = f' · <a href="{_h(x["kalshi_url"])}">Kalshi</a>' if x.get("kalshi_url") else ""
            out.append(f"\n<b>{x['tier']} {side}</b> · {_h(x['confidence']['label'])}\n{_h(x['title'])}\n"
                       f"<code>{_h(x['ticker'])}</code>\nentry {price} · model {mp} vs mkt {mk} · {edge} · "
                       f"{int((x['secs_to_close'] or 0)//60)} min{link}")
        out.append("\n/why TICKER for details")
        return "\n".join(out)

    def best_text(self) -> str:
        t = self.t
        c = t.best_candidate()
        if c is None:
            sens = t.store.data["notifications"]["sensitivity"]
            return f"No qualifying opportunities (sensitivity: {sens}). /top lists weaker contracts for research."
        from .alerts import format_alert
        return format_alert(c, "opportunity", t.store.data["dashboard_url"].rstrip("/")).data["html"]

    def why_text(self, ticker: str) -> str:
        t = self.t
        if not ticker:
            return "Usage: /why KXBTCD-26NOV2718-T95000 (copy a ticker from /top or an alert)"
        ticker = ticker.upper()
        if ticker not in t.markets:
            return f"Unknown or expired contract <code>{_h(ticker)}</code>."
        x = t.signal_detail(ticker)
        if x is None:
            return "No current analysis for this contract yet."
        if x["tier"] == "NO_TRADE":
            reasons = "; ".join((t.signals[ticker].reasons or ["no executable edge"])[:3])
            return (f"<b>NO TRADE</b> · {_h(x['title'])}\n<code>{_h(ticker)}</code>\nWhy: {_h(reasons)}"
                    + (f'\n<a href="{_h(x["kalshi_url"])}">Open on Kalshi</a>' if x.get("kalshi_url") else ""))
        from .alerts import format_alert
        html = format_alert(x, "watchlist" if x["tier"] == "WATCHLIST" else "opportunity",
                            t.store.data["dashboard_url"].rstrip("/"), [{"ticker": r} for r in x.get("related", [])]).data["html"]
        crit = (x.get("confidence") or {}).get("criteria") or []
        if crit:
            html += "\n\n<b>CONFIDENCE CRITERIA:</b>\n" + "\n".join(
                f"{c['points']:+d} {_h(c['name'])} — {_h(c['note'])}" for c in crit)
            if x["confidence"].get("cap"):
                html += f"\ncap: {_h(x['confidence']['cap'])}"
        return html
