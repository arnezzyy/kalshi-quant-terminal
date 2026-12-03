"""FastAPI app: REST + a WebSocket push hub for the dashboard. No credentials are ever returned."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import desc, select

from ..config import Asset, get_settings
from ..decision.engine import decide
from ..service import Terminal
from ..storage import schema as S

log = logging.getLogger("kqt.api")
STATE: dict = {}


def term() -> Terminal:
    t = STATE.get("terminal")
    if t is None:
        raise HTTPException(503, "terminal not started")
    return t


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    t = Terminal(get_settings(), start_network=STATE.get("start_network", True))
    STATE["terminal"] = t
    await t.start()
    yield
    await t.stop()


app = FastAPI(title="Kalshi Quant Terminal", version="0.1.0-stage1", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3100", "http://127.0.0.1:3100"],
                   allow_methods=["*"], allow_headers=["*"])


@app.get("/api/health")
def health():
    t = term()
    st = t.status()
    return {"ok": True, "health": st["health"], "live_trading_enabled": False, "stage": 1}


@app.get("/api/status")
def status():
    return term().status()


@app.get("/api/config")
def config():
    return get_settings().public_view()


@app.get("/api/markets")
def markets(asset: str | None = None):
    rows = term().market_rows()
    return [r for r in rows if asset is None or r["asset"] == asset.upper()]


@app.get("/api/opportunities")
def opportunities():
    return [d.to_public() for d in term().opportunities]


@app.get("/api/decisions")
def decisions(action: str | None = None, asset: str | None = None, limit: int = 500):
    out = [d.to_public() for d in term().decisions.values()
           if (action is None or d.action == action) and (asset is None or d.asset == asset.upper())]
    out.sort(key=lambda d: d["rank_score"], reverse=True)
    return out[:limit]


@app.get("/api/inspect/{ticker}")
def inspect(ticker: str):
    r = term().inspect(ticker)
    if r is None:
        raise HTTPException(404, "unknown ticker")
    return r


@app.get("/api/chart/{ticker}")
def chart(ticker: str):
    r = term().chart(ticker)
    if r is None:
        raise HTTPException(404, "unknown ticker")
    return r


@app.get("/api/benchmark/{asset}")
def benchmark(asset: str, minutes: int = 120):
    t = term()
    try:
        a = Asset(asset.upper())
    except ValueError:
        raise HTTPException(404, "unknown asset")
    import time as _t
    since = int((_t.time() - minutes * 60) * 1000)
    ser = t.bench.for_asset(a)
    return {"asset": a.value, "index_id": ser.index_id, "official": True,
            "ticks": [(x.source_ts_ms, x.value, x.avg60) for x in ser.ticks if x.source_ts_ms >= since],
            "reference": [(x.ts_ms, x.price) for x in list(t.ref.history[a]) if x.ts_ms >= since][-5000:]}


@app.get("/api/cross")
def cross():
    return [o.to_public() for o in term().cross_outputs]


@app.get("/api/news")
def news(asset: str | None = None, limit: int = 150):
    t = term()
    items = [n.to_public() for n in t.news.recent(limit) if asset is None or asset.upper() in n.assets]
    return {"items": items, "sources": t.news.source_status, "duplicates_dropped": t.news.duplicates_dropped,
            "calendar": t.calendar}


@app.get("/api/paper/summary")
def paper_summary():
    return term().paper.summary()


@app.get("/api/paper/positions")
def paper_positions():
    t = term()
    out = []
    for p in t.paper.positions.values():
        row = p.to_row()
        if p.status == "open":
            row.update(p.mark(t.books.get(p.ticker)))
        out.append(row)
    out.sort(key=lambda r: r["opened_ts_ms"] or 0, reverse=True)
    return out


@app.get("/api/paper/orders")
def paper_orders(limit: int = 300):
    t = term()
    return sorted((o.to_public() for o in t.paper.orders.values()), key=lambda o: o["created_ts_ms"], reverse=True)[:limit]


class ManualPaper(BaseModel):
    ticker: str
    side: str | None = None   # if given, must match the engine's chosen side


@app.get("/api/paper/analytics")
def paper_analytics():
    from ..paper.analytics import analytics
    t = term()
    pos, marks = [], {}
    for p in t.paper.positions.values():
        row = p.to_row()
        if p.status == "open":
            mk = p.mark(t.books.get(p.ticker))
            row.update(mk)
            if mk.get("unrealized_mid") is not None:
                marks[(p.ticker, p.side)] = mk["unrealized_mid"]
        pos.append(row)
    orders = [o.to_public() for o in t.paper.orders.values()]
    return analytics(pos, orders, float(t.risk.limits.capital), t.paper.exposure().by_event, marks)


@app.post("/api/paper/trade")
async def paper_trade(req: ManualPaper):
    """Manual paper trade request. It still goes through the unified decision engine and risk limits."""
    t = term()
    d = t.decisions.get(req.ticker)
    m = t.markets.get(req.ticker)
    if d is None or m is None:
        raise HTTPException(404, "no current decision for ticker")
    if d.action != "TRADE":
        return {"accepted": False, "reason": "decision engine says NO_TRADE", "reasons": d.reasons}
    if req.side and req.side != d.side:
        return {"accepted": False, "reason": f"engine recommends {d.side}, not {req.side}"}
    o = await t.paper.submit(d, m, t.books.get, wait=True)
    if o is None:
        return {"accepted": False, "reason": "blocked by duplicate/cooldown/kill-switch guard"}
    return {"accepted": True, "order": o.to_public()}


class KillReq(BaseModel):
    on: bool
    reason: str = "manual"


@app.post("/api/killswitch")
async def killswitch(req: KillReq):
    return await term().set_kill_switch(req.on, req.reason)


@app.get("/api/notifications")
def notifications():
    return [n.to_public() for n in term().notifier.recent]


@app.get("/api/notifications/history")
def notifications_history(limit: int = 300, kind: str | None = None, tier: str | None = None, ticker: str | None = None):
    from ..service import recent_alert_history
    return recent_alert_history(term().engine, min(max(1, limit), 2000), kind, tier, ticker)


@app.post("/api/notifications/test")
async def notifications_test(body: dict | None = None):
    t = term()
    chans = (body or {}).get("channels") or ["inapp", "telegram", "discord"]
    return {"results": await t.notifier.test(chans, t.store.data["dashboard_url"].rstrip("/"))}


def _esc_html(x: str) -> str:
    return x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


@app.post("/api/notifications/test_alert")
async def notifications_test_alert(body: dict | None = None):  # noqa: C901
    """Send a FORMAT TEST of the opportunity alert built from a REAL live contract's current analysis (no fabricated
    signal). Picks the best current EXPERIMENTAL, else WATCHLIST contract unless a ticker is given. Clearly marked TEST."""
    from ..notify.alerts import format_alert
    from ..notify.notifier import Notification
    t = term()
    ticker = (body or {}).get("ticker")
    if not ticker:
        order = {"VALIDATED": 0, "EXPERIMENTAL": 1, "WATCHLIST": 2}
        cands = [(order[c["tier"]], -abs(c.get("model_minus_market") or 0), tk) for tk, c in t.classes.items()
                 if c.get("tier") in order and tk in t.markets]
        if not cands:
            raise HTTPException(409, "no live experimental or watchlist contract right now")
        ticker = sorted(cands)[0][2]
    c = t.signal_detail(ticker)
    if c is None or not c.get("side"):
        raise HTTPException(404, "no current analysis with a side for that contract")
    n = format_alert(c, "watchlist" if c["tier"] == "WATCHLIST" else "opportunity",
                     t.store.data["dashboard_url"].rstrip("/"), [])      # no "also qualifying" list in format tests
    from ..notify.alerts import disqualify_reason
    cand = t._candidate(ticker, t.classes[ticker], time.time())
    st_ = t.store.data
    why_not = None if cand is None else disqualify_reason(cand, t.store.preset(), st_["notifications"]["categories"],
                                                          set(st_["monitored_assets"]))
    verdict = (f"It does NOT pass your {st_['notifications']['sensitivity']} filters ({why_not}), so it is NOT a "
               "recommendation and would not be pushed." if why_not else
               f"It currently passes your {st_['notifications']['sensitivity']} filters.")
    note = ("🧪 <b>[TEST FORMAT — NOT A TRADE ALERT]</b> Real live data for one contract, sent on request only to show "
            f"the layout. {_esc_html(verdict)}\n\n")
    test = Notification("test", "[TEST FORMAT] " + n.title, f"[TEST FORMAT — NOT A TRADE ALERT] {verdict}\n" + n.body,
                        dedupe_key=f"testfmt:{ticker}:{time.time()}", data={**n.data, "html": note + n.data["html"]})
    res = {}
    if t.notifier.telegram_enabled:
        res["telegram"] = await t.notifier._telegram(test)
    t.notifier.recent.appendleft(test)
    t.archiver.put("alert_history", {"ts_ms": test.ts_ms, "kind": "test", "severity": "info", "title": test.title,
                                     "body": test.body, "ticker": ticker, "tier": c["tier"],
                                     "channels": ["inapp"] + (["telegram"] if res.get("telegram", {}).get("ok") else []),
                                     "note": "format test", "data": {"results": res}})
    return {"ticker": ticker, "tier": c["tier"], "kalshi_url": c.get("kalshi_url"), "results": res,
            "passes_filters": why_not is None, "filter_verdict": verdict,
            "confidence": (c.get("confidence") or {}).get("label"), "paper_status": c.get("paper_status")}


@app.get("/api/settings")
def settings_get():
    from ..settings_store import PRESETS
    t = term()
    caps = {k: str(v) for k, v in t.risk_caps.items()}
    return {"settings": t.store.get(), "secrets": t.store.secrets_public(), "presets": PRESETS,
            "paper_risk_caps": caps, "paper_risk_effective": {k: str(getattr(t.risk.limits, k)) for k in caps},
            "paper_daily_loss_cap": str(t.risk.limits.daily_loss_cap), "paper_capital": str(t.risk.limits.capital)}


@app.put("/api/settings")
def settings_put(patch: dict):
    t = term()
    try:
        pr = patch.get("paper_risk")
        if pr is not None:                                  # tighten-only: values above the .env caps are clamped
            clean = {}
            for k in ("per_position_usd", "event_usd", "daily_loss_usd"):
                v = (pr or {}).get(k)
                if v not in (None, ""):
                    if float(v) <= 0:
                        raise ValueError(f"{k} must be > 0")
                    if k == "daily_loss_usd":                 # user-adjustable both ways, up to the paper capital
                        if float(v) > float(t.risk.limits.capital):
                            raise ValueError(f"daily loss limit cannot exceed the paper capital (${t.risk.limits.capital})")
                        clean[k] = str(float(v))
                    else:                                    # tighten-only
                        clean[k] = str(min(float(v), float(t.risk_caps[k])))
            patch = {**patch, "paper_risk": clean}
        t.store.update(patch)
        t.apply_settings()
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, str(e))
    t.archiver.put("audit_log", {"ts_ms": int(time.time() * 1000), "kind": "settings_update",
                                 "data": {"keys": list(patch), "paper_risk": patch.get("paper_risk"),
                                          "daily_loss_cap": str(t.risk.limits.daily_loss_cap)}})
    return settings_get()


@app.post("/api/settings/telegram")
def settings_telegram(body: dict):
    """Store Telegram credentials locally (data/secrets.json, 0600). Values are never returned by the API."""
    t = term()
    t.store.set_secrets(telegram_bot_token=body.get("bot_token"), telegram_chat_id=body.get("chat_id"))
    t.notifier.configure(t.store.secret("telegram_bot_token"), t.store.secret("telegram_chat_id"))
    t.archiver.put("audit_log", {"ts_ms": int(time.time() * 1000), "kind": "telegram_configured", "data": {}})
    return t.store.secrets_public()


@app.post("/api/settings/telegram/detect_chat")
async def settings_telegram_detect():
    """After you message your bot, read its recent updates to find your chat id (local call to api.telegram.org)."""
    t = term()
    tok = t.store.secret("telegram_bot_token")
    if not tok:
        raise HTTPException(400, "save the bot token first")
    if t.tg_bot is not None and t.tg_bot.polling:
        # the bot is long-polling getUpdates (a 2nd concurrent call gets HTTP 409): use the chats it has seen
        found = list(t.tg_bot.seen_chats.values())
    else:
        r = await t.http.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=10)
        if r.status_code != 200:
            raise HTTPException(400, f"Telegram rejected the token (HTTP {r.status_code})")
        chats = {}
        for u in r.json().get("result", []):
            ch = (u.get("message") or u.get("channel_post") or {}).get("chat") or {}
            if ch.get("id") is not None:
                chats[ch["id"]] = {"id": ch["id"], "type": ch.get("type"),
                                   "name": ch.get("title") or ch.get("username") or ch.get("first_name")}
        found = list(chats.values())
    if len(found) == 1:
        t.store.set_secrets(telegram_chat_id=str(found[0]["id"]))
        t.notifier.configure(telegram_chat=str(found[0]["id"]))
    return {"chats": found, "saved": len(found) == 1, "secrets": t.store.secrets_public(),
            "hint": None if found else "No messages found: open your bot in Telegram, press Start / send any message, "
                                       "then try again."}


@app.post("/api/settings/discord")
def settings_discord(body: dict):
    t = term()
    url = (body.get("webhook_url") or "").strip()
    if url and not url.startswith("https://discord.com/api/webhooks/"):
        raise HTTPException(400, "expected a https://discord.com/api/webhooks/... URL")
    t.store.set_secrets(discord_webhook_url=url)
    t.notifier.configure(discord_url=t.store.secret("discord_webhook_url"))
    return t.store.secrets_public()


@app.get("/api/research/hypotheses")
def research_hypotheses():
    """Pre-registered hypotheses (drafts until the user approves freezing) and the lockbox seal. Read-only."""
    import glob
    from pathlib import Path as _P
    t = term()
    if t.hypotheses is None:
        raise HTTPException(503, "hypothesis registry unavailable")
    rdir = t.parquet_root / "research" / "reports"
    diags = sorted(glob.glob(str(rdir / "stage2x_diag_*.json")))
    diag = json.loads(_P(diags[-1]).read_text()) if diags else None
    brief = None
    if diag:
        brief = {"source": _P(diags[-1]).name, "data_role": diag.get("data_role"),
                 "assets": {a: {"beta_fresh": x.get("B_beta_liquid_fresh60s"), "logloss_fresh": x.get("A_liquid_fresh60s"),
                                "selected": x.get("C_selected"), "by_tau": x.get("C_by_tau_min"), "by_spread": x.get("C_by_spread")}
                            for a, x in diag.get("assets", {}).items()},
                 "favourite_longshot": diag.get("D_favourite_longshot", {}).get("pooled_by_ask_spread_le_2c")}
    return _jsonable({"hypotheses": t.hypotheses.latest(), "lockbox": t.hypotheses.lockbox_state(),
                      "diagnosis": brief, "nightly_backfill": t.nightly_backfill,
                      "note": "Drafts are not frozen. Freezing (X2) and the single lockbox opening (X3) require explicit user approval."})


@app.get("/api/conditions")
def conditions():
    t = term()
    return {"assets": t.conditions, "cross_corr": t.cross_corr}


@app.post("/api/debug/ws_drop")
async def debug_ws_drop():
    """Operational test: drop the Kalshi WebSocket to exercise reconnect, resync and stale-feed gating.
    The API binds to 127.0.0.1 only."""
    t = term()
    return {"dropped": await t.ws.drop_connection(), "reconnects_before": t.ws.reconnects}


@app.get("/api/storage")
def storage():
    return _jsonable(term().storage_view())


class RetentionApprove(BaseModel):
    plan_id: str
    confirm: bool = False      # must be explicitly true: permanent deletion of research data


@app.post("/api/storage/retention/plan")
async def retention_plan():
    t = term()
    plan = await asyncio.to_thread(t.guard.create_plan, "manual request")
    return plan or {"plan": None, "detail": "no detailed partitions older than the retention window with verified summaries"}


@app.post("/api/storage/retention/approve")
async def retention_approve(req: RetentionApprove):
    if not req.confirm:
        raise HTTPException(400, "set confirm=true to permanently delete the files in this plan")
    t = term()
    try:
        return await asyncio.to_thread(t.guard.execute_plan, req.plan_id, True)
    except KeyError:
        raise HTTPException(404, "unknown plan")


class PauseReq(BaseModel):
    tables: list[str]
    reason: str = "manual"


@app.post("/api/storage/pause")
async def storage_pause(req: PauseReq):
    t = term()
    t.guard.set_manual_pause(set(req.tables), req.reason)
    st = await asyncio.to_thread(t.guard.evaluate)
    t.archiver.put("audit_log", {"ts_ms": int(__import__("time").time() * 1000), "kind": "storage_pause",
                                 "data": {"tables": req.tables, "reason": req.reason}})
    return {"paused_tables": st.paused_tables, "manual": t.guard.manual_pauses()}


@app.post("/api/storage/resume")
async def storage_resume(req: PauseReq):
    t = term()
    t.guard.clear_manual_pause(set(req.tables) if req.tables else None)
    st = await asyncio.to_thread(t.guard.evaluate)
    t.archiver.put("audit_log", {"ts_ms": int(__import__("time").time() * 1000), "kind": "storage_resume",
                                 "data": {"tables": req.tables, "reason": req.reason}})
    return {"paused_tables": st.paused_tables, "manual": t.guard.manual_pauses()}


class RestoreReq(BaseModel):
    confirm: bool = False
    reason: str = "user"


@app.post("/api/storage/restore_full")
async def storage_restore_full(req: RestoreReq):
    """Return to L0 FULL collection. Never automatic; refused unless storage policy currently allows it."""
    if not req.confirm:
        raise HTTPException(400, "set confirm=true to restore full-detail collection")
    t = term()
    try:
        info = await asyncio.to_thread(t.guard.restore_full_collection, req.reason)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    t.apply_collection_level()
    return info


class SimReq(BaseModel):
    free_gb: float | None = None
    archive_gb: float | None = None
    minutes: float = 3


@app.post("/api/debug/storage_simulate")
async def storage_simulate(req: SimReq):
    """Practical low-disk test: the guard sees simulated free/archive values for a few minutes."""
    t = term()
    t.guard.simulate(req.free_gb, req.archive_gb, req.minutes)
    st = await asyncio.to_thread(t.guard.evaluate)
    t.apply_collection_level()
    return {"state": st.state, "level": st.level, "target_level": st.target_level, "paused_tables": st.paused_tables,
            "backfill_allowed": st.backfill_allowed, "reasons": st.reasons,
            "recording": {"focus_per_event": t.focus_k, "archive_depth_deltas": t.archive_deltas,
                          "net_window_ms": t.netter.window_ms}}


@app.get("/api/research/summary")
async def research_summary():
    """Latest Stage 2 report + strategy registry + backfill coverage. Everything here is historical/simulated."""
    import glob
    from pathlib import Path as _P
    from sqlalchemy import text as _t
    t = term()
    rdir = t.parquet_root / "research" / "reports"
    reports = sorted(glob.glob(str(rdir / "stage2_*.json")))
    latest = json.loads(_P(reports[-1]).read_text()) if reports else None
    from ..research.registry import research_engine as _re
    with _re().connect() as c:
        try:
            cov = [dict(r) for r in c.execute(_t("SELECT dataset, COUNT(*) parts, SUM(rows) rows, SUM(bytes) bytes, "
                                                 "MIN(part_key) first_key, MAX(part_key) last_key FROM backfill_state "
                                                 "GROUP BY dataset")).mappings()]
        except Exception:  # noqa: BLE001
            cov = []
        pass
    from ..research.registry import Registry, research_engine
    try:
        reg = Registry(research_engine())
        strategies = reg.strategies()
        with reg.engine.connect() as rc:
            n_exp = rc.execute(_t("SELECT COUNT(*) FROM experiments")).scalar()
    except Exception:  # noqa: BLE001
        strategies, n_exp = [], 0
    return _jsonable({"latest_report": latest, "report_file": reports[-1] if reports else None,
                      "reports": [__import__("os").path.basename(x) for x in reports[-10:]],
                      "backfill_coverage": cov, "strategies": strategies, "experiments_logged": n_exp,
                      "labels": {"tier_q": "historical top-of-book quotes; conservative fills; exploratory unless noted",
                                 "tier_d": "own order-book archive (since 2026-11-23)"}})


@app.get("/api/integrity")
def integrity():
    return term().integrity()


@app.get("/api/audit")
def audit(limit: int = 200):
    t = term()
    with t.engine.connect() as c:
        rows = c.execute(select(S.audit_log).order_by(desc(S.audit_log.c.ts_ms)).limit(limit)).mappings().all()
    return [dict(r) for r in rows]


@app.get("/api/history/decisions")
def history_decisions(ticker: str | None = None, action: str | None = None, limit: int = 500):
    t = term()
    q = select(S.decisions).order_by(desc(S.decisions.c.ts_ms)).limit(limit)
    if ticker:
        q = q.where(S.decisions.c.ticker == ticker)
    if action:
        q = q.where(S.decisions.c.action == action)
    with t.engine.connect() as c:
        return [dict(r) for r in c.execute(q).mappings().all()]


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    t = term()
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=5)
    nq: asyncio.Queue = asyncio.Queue(maxsize=100)
    t.listeners.append(q)
    t.notifier.subscribers.append(nq)
    try:
        while True:
            get_tick = asyncio.ensure_future(q.get())
            get_note = asyncio.ensure_future(nq.get())
            done, pending = await asyncio.wait({get_tick, get_note}, return_when=asyncio.FIRST_COMPLETED, timeout=15)
            for p in pending:
                p.cancel()
            if not done:
                await ws.send_json({"type": "ping"})
                continue
            for d in done:
                item = d.result()
                if isinstance(item, dict):
                    await ws.send_json(_jsonable(item))
                else:
                    await ws.send_json({"type": "notification", "notification": item.to_public()})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if q in t.listeners:
            t.listeners.remove(q)
        if nq in t.notifier.subscribers:
            t.notifier.subscribers.remove(nq)


def _jsonable(x):
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    return x
