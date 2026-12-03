"""Notifications: browser (pushed over the dashboard WebSocket; the frontend raises a Notification) and Telegram.

Dedupe: each notification carries a `dedupe_key`; the same key is suppressed for `ttl_s`. Trade alerts are
also dropped once their signal has expired (`expires_ms`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import asdict, dataclass, field

import httpx

from ..timefmt import et_time

log = logging.getLogger("kqt.notify")


@dataclass
class Notification:
    kind: str          # opportunity | signal_change | news | fill | reject | cancel | settlement | risk | feed
    title: str
    body: str
    dedupe_key: str
    ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    expires_ms: int | None = None
    severity: str = "info"     # info | warn | critical
    data: dict = field(default_factory=dict)

    def to_public(self) -> dict:
        return asdict(self)


class Notifier:
    """Channels: in-app (always recorded + pushed to dashboard sockets; the browser raises a desktop notification when
    enabled), Telegram (bot API) and Discord (webhook). A `router(n) -> (channels, note)` set by the Terminal applies
    per-category settings and quiet hours."""

    def __init__(self, telegram_token: str = "", telegram_chat: str = "", archiver=None,
                 client: httpx.AsyncClient | None = None, discord_url: str = ""):
        self.tg_token, self.tg_chat, self.discord_url = telegram_token, telegram_chat, discord_url
        self.archiver = archiver
        self.client = client or httpx.AsyncClient(timeout=10)
        self.recent: deque[Notification] = deque(maxlen=300)
        self._seen: dict[str, float] = {}
        self.subscribers: list[asyncio.Queue] = []
        self.enabled_kinds = {"opportunity", "opportunity_improved", "opportunity_invalid", "opportunity_expired", "watchlist",
                              "signal_change", "news", "fill", "reject", "cancel", "settlement", "risk", "feed",
                              "stale", "market_move", "storage", "test"}
        self.telegram_kinds = {"opportunity", "opportunity_improved", "opportunity_invalid", "opportunity_expired", "watchlist", "fill",
                               "reject", "settlement", "risk", "feed", "stale", "market_move", "storage", "news", "test"}
        self.router = None
        self.telegram_errors = self.telegram_sent = 0
        self.discord_errors = self.discord_sent = 0
        self.last_error: str | None = None

    def configure(self, telegram_token: str | None = None, telegram_chat: str | None = None,
                  discord_url: str | None = None) -> None:
        if telegram_token is not None:
            self.tg_token = telegram_token
        if telegram_chat is not None:
            self.tg_chat = telegram_chat
        if discord_url is not None:
            self.discord_url = discord_url

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.tg_token and self.tg_chat)

    @property
    def discord_enabled(self) -> bool:
        return bool(self.discord_url)

    def _is_dup(self, key: str, ttl_s: float) -> bool:
        now = time.time()
        if key in self._seen and now - self._seen[key] < ttl_s:
            return True
        self._seen[key] = now
        if len(self._seen) > 5000:
            cutoff = now - 3600
            self._seen = {k: v for k, v in self._seen.items() if v > cutoff}
        return False

    async def send(self, n: Notification, ttl_s: float = 900) -> bool:
        if n.kind not in self.enabled_kinds:
            return False
        if n.expires_ms and n.expires_ms < int(time.time() * 1000):
            return False
        if self._is_dup(n.dedupe_key, ttl_s):
            return False
        allowed, note = ({"inapp", "telegram", "discord"}, None) if self.router is None else self.router(n)
        if allowed is None:                       # category disabled entirely
            return False
        self.recent.appendleft(n)
        channels = ["inapp"]
        for q in list(self.subscribers):
            try:
                q.put_nowait(n)
            except asyncio.QueueFull:
                pass
        if "telegram" in allowed and self.telegram_enabled and n.kind in self.telegram_kinds:
            channels.append("telegram")
            asyncio.create_task(self._telegram(n))
        if "discord" in allowed and self.discord_enabled and n.kind in self.telegram_kinds:
            channels.append("discord")
            asyncio.create_task(self._discord(n))
        n.data = {**(n.data or {}), "channels": channels, **({"routing_note": note} if note else {})}
        if self.archiver:
            self.archiver.put("notifications", {"dedupe_key": n.dedupe_key, "kind": n.kind, "title": n.title,
                                                "body": n.body, "channels": channels, "ts_ms": n.ts_ms,
                                                "expires_ts_ms": n.expires_ms})
            self.archiver.put("alert_history", {"ts_ms": n.ts_ms, "kind": n.kind, "severity": n.severity,
                                                "title": n.title, "body": n.body, "ticker": (n.data or {}).get("ticker"),
                                                "tier": (n.data or {}).get("tier"), "channels": channels,
                                                "note": note, "data": n.data})
        return True

    def load_history(self, rows: list[dict]) -> None:
        """Restore the in-app list after a restart (rows newest first)."""
        for r in reversed(rows):
            self.recent.appendleft(Notification(r["kind"], r["title"], r["body"], dedupe_key=f"hist:{r['id']}",
                                                ts_ms=r["ts_ms"], severity=r.get("severity") or "info",
                                                data=r.get("data") or {}))

    def _tg_text(self, n: Notification) -> str:
        if (n.data or {}).get("html"):
            return n.data["html"][:4000]                    # pre-rendered, already HTML-escaped by the formatter
        link = (n.data or {}).get("link")
        body = _html(n.body)
        if link:
            body = body.replace(_html(link), f'<a href="{_html(link)}">{_html(link)}</a>')
        return f"<b>{_html(n.title)}</b>\n{body}"[:4000]

    async def _telegram(self, n: Notification) -> dict:
        try:
            r = await self.client.post(f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                                       json={"chat_id": self.tg_chat, "text": self._tg_text(n), "parse_mode": "HTML",
                                             "disable_web_page_preview": True})
            if r.status_code != 200:
                self.telegram_errors += 1
                desc = ""
                try:
                    desc = r.json().get("description", "")
                except ValueError:
                    pass
                self.last_error = f"telegram HTTP {r.status_code} {desc}"[:200]
                log.warning("telegram HTTP %s %s", r.status_code, desc)
                return {"ok": False, "status": r.status_code, "error": desc or f"HTTP {r.status_code}"}
            self.telegram_sent += 1
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            self.telegram_errors += 1
            self.last_error = f"telegram {type(e).__name__}"
            log.warning("telegram error %r", e)
            return {"ok": False, "error": type(e).__name__}

    async def _discord(self, n: Notification) -> dict:
        try:
            r = await self.client.post(self.discord_url, json={"content": f"**{n.title}**\n{n.body}"[:1900]})
            if r.status_code not in (200, 204):
                self.discord_errors += 1
                return {"ok": False, "status": r.status_code}
            self.discord_sent += 1
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            self.discord_errors += 1
            return {"ok": False, "error": type(e).__name__}

    async def test(self, channels: list[str], dashboard_url: str) -> dict:
        """Send a clearly-labelled test message on each requested channel and report the real delivery result."""
        n = Notification("test", "[TEST] Kalshi Quant Terminal notification",
                         "This is a test alert. No opportunity is implied.\n"
                         f"Sent {time.strftime('%Y-%m-%d %H:%M:%S %Z')}.\nOpen: {dashboard_url}/",
                         dedupe_key=f"test:{time.time()}", data={"link": f"{dashboard_url}/"})
        out: dict = {}
        if "inapp" in channels or "browser" in channels:
            self.recent.appendleft(n)
            for q in list(self.subscribers):
                try:
                    q.put_nowait(n)
                except asyncio.QueueFull:
                    pass
            out["inapp"] = {"ok": True, "subscribers": len(self.subscribers)}
        if "telegram" in channels:
            out["telegram"] = await self._telegram(n) if self.telegram_enabled else {"ok": False, "error": "not configured"}
        if "discord" in channels:
            out["discord"] = await self._discord(n) if self.discord_enabled else {"ok": False, "error": "not configured"}
        if self.archiver:
            self.archiver.put("alert_history", {"ts_ms": n.ts_ms, "kind": "test", "severity": "info", "title": n.title,
                                                "body": n.body, "ticker": None, "tier": None,
                                                "channels": [k for k, v in out.items() if v.get("ok")],
                                                "note": None, "data": {"results": out}})
        return out


def _html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _esc(s: str) -> str:
    for ch in ("_", "*", "`", "["):
        s = s.replace(ch, "\\" + ch)
    return s


def opportunity_notification(d, market) -> Notification:
    """Trade recommendation with all fields required by the spec (§6)."""
    side_eval = d.yes if d.side == "yes" else d.no
    body = (f"{d.ticker} ({d.asset}) — BUY {d.side.upper()} ×{d.qty}\n"
            f"Entry ≤ {d.entry_price} (avg {d.avg_price}); fair P({d.side})={side_eval.prob:.3f}, "
            f"conservative {side_eval.prob_conservative:.3f}\n"
            f"Cons. edge/contract {d.cons_ev_per_contract}; max stake ${d.max_loss}\n"
            f"Expires {et_time(market.close_time)} ({d.secs_to_close:.0f}s)\n"
            f"PAPER MODE. {d.explanation[:300]}")
    return Notification("opportunity", f"Opportunity: {d.side.upper()} {d.ticker}", body,
                        dedupe_key=f"opp:{d.ticker}:{d.side}", expires_ms=int(market.close_ts * 1000),
                        data={"decision_id": d.id, "ticker": d.ticker})
