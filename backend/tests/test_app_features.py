"""Application-milestone features: signal classification, alert engine (spam control), settings/secrets, notifier
routing, market-condition analysis."""
import asyncio
import json
import os
import stat
from datetime import datetime

import httpx
import numpy as np
import pytest

from kqt import analysis as AN
from kqt.classify import checks_from_reasons, classify, mark_related
from kqt.notify.alerts import AlertEngine, format_alert, in_quiet_hours, qualifies
from kqt.notify.notifier import Notification, Notifier
from kqt.settings_store import DEFAULTS, PRESETS, SettingsStore


def _d(action="TRADE", side="yes", p=0.86, asset="SOL", secs=1800, price="0.82", reasons=None):
    return {"action": action, "side": side if action == "TRADE" else None, "prob_yes": p, "asset": asset,
            "secs_to_close": secs, "entry_price": price if action == "TRADE" else None, "cons_ev_per_contract": "0.0300",
            "reasons": reasons or ([] if action == "TRADE" else ["no side clears costs + uncertainty margin"]),
            "yes": {"avg_price": price}, "no": {"avg_price": None}}


# ---------------------------------------------------------------- classification
def test_trade_is_experimental_unless_registry_validated():
    r = classify(_d(), mid=0.81, spread=0.01, book_age_s=1, validated=set(), version="A-1.1")
    assert r["tier"] == "EXPERIMENTAL" and r["label"] == "EXPERIMENTAL PAPER-TRADE CANDIDATE" and not r["validated"]
    assert "not statistically validated" in r["evidence"].lower() or "no strategy" in r["evidence"].lower()
    r2 = classify(_d(), mid=0.81, spread=0.01, book_age_s=1, validated={("A_digital", "A-1.1")}, version="A-1.1")
    assert r2["tier"] == "VALIDATED"


def test_watchlist_vs_no_trade_and_checks():
    w = classify(_d("NO_TRADE", p=0.30), mid=0.20, spread=0.02, book_age_s=1, validated=set(), watch_gap=0.05)
    assert w["tier"] == "WATCHLIST" and w["side"] == "yes" and "not demonstrated" in w["why"]
    n = classify(_d("NO_TRADE", p=0.21), mid=0.20, spread=0.02, book_age_s=1, validated=set(), watch_gap=0.05)
    assert n["tier"] == "NO_TRADE"
    stale = classify(_d("NO_TRADE", p=0.40, reasons=["BENCHMARK_STALE: 9s > 5s"]), mid=0.20, spread=0.02,
                     book_age_s=1, validated=set())
    assert stale["tier"] == "NO_TRADE"                       # no watchlist on stale official data
    c = checks_from_reasons(["spread 0.12 > max 0.10", "per-position cap exhausted"], "NO_TRADE")
    assert not c["spread"] and not c["risk"] and c["benchmark"] and not c["edge"]


def test_cautions_encode_stage25_lessons_and_related_strikes():
    r = classify(_d(asset="BTC", price="0.40", secs=300), mid=0.35, spread=0.05, book_age_s=90, validated=set())
    assert set(r["cautions"]) >= {"low_info_asset", "longshot", "wide_spread", "late", "stale_book"}
    recs = {"A": dict(r, cautions=list(r["cautions"]), caution_text=list(r["caution_text"])),
            "B": dict(r, cautions=[], caution_text=[]), "C": {"tier": "NO_TRADE", "cautions": [], "caution_text": []}}
    mark_related(recs, {"A": "E1", "B": "E1", "C": "E1"})
    assert "related_strikes" in recs["B"]["cautions"] and recs["B"]["related"] == ["A"]
    assert "related" not in recs["C"]


# ---------------------------------------------------------------- alert engine
def _c(t="KXSOLD-26NOV2519-T250", ev="KXSOLD-26NOV2519", tier="EXPERIMENTAL", cons=0.03, spread=0.01, depth=50,
       secs=1800, cautions=(), side="yes", gap=0.04):
    return {"ticker": t, "event": ev, "asset": "SOL", "title": "SOL above 250", "side": side, "tier": tier,
            "cons_ev": cons if tier != "WATCHLIST" else None, "gap": gap, "entry_price": "0.82", "side_price": 0.82,
            "model_p_side": 0.86, "market_p_side": 0.815, "depth": depth, "spread": spread, "uncertainty": 0.02,
            "secs_to_close": secs, "close_ts": 1_000_000 + secs, "strategy": "A_digital", "version": "A-1.1",
            "snapshot_ts": 1_000_000, "why": "passes gates", "cautions": list(cautions), "caution_text": []}


CFG = json.loads(json.dumps(DEFAULTS["notifications"]))
CFG.update(cooldown_min=15, hourly_limit=12)        # legacy pacing for the behaviour tests below
MON = {"BTC", "ETH", "SOL", "XRP", "HYPE"}


def _run(eng, cands, now, cfg=CFG, preset="balanced"):
    return eng.evaluate(cands, cfg, PRESETS[preset], MON, "http://localhost:3100", now)


def test_alert_confirmed_once_then_silent_until_material_change_after_cooldown():
    e = AlertEngine()
    now = 1_000_000.0
    assert _run(e, [_c()], now) == []                                         # pending: must persist confirm_s
    out = _run(e, [_c()], now + 25)
    assert [n.kind for n in out] == ["opportunity"]
    assert _run(e, [_c()], now + 30) == []                                     # unchanged → silent
    assert _run(e, [_c(cons=0.06)], now + 60) == []                            # better but inside 15-min cooldown
    out = _run(e, [_c(cons=0.06)], now + 25 + 16 * 60)
    assert [n.kind for n in out] == ["opportunity_improved"] and "→" in out[0].body
    assert _run(e, [_c(cons=0.065)], now + 25 + 40 * 60) == []                 # +0.5¢ < 1¢ material threshold


def test_invalidation_after_grace_and_silent_expiry():
    e = AlertEngine()
    now = 1_000_000.0
    _run(e, [_c()], now)
    _run(e, [_c()], now + 25)                                                  # alerted
    assert _run(e, [_c(spread=0.20)], now + 30) == []                          # brief failure: grace period
    out = _run(e, [_c(spread=0.20)], now + 30 + 61)
    assert [n.kind for n in out] == ["opportunity_invalid"]
    e2 = AlertEngine()
    _run(e2, [_c(t="X-1", ev="X")], now)
    _run(e2, [_c(t="X-1", ev="X")], now + 25)
    assert _run(e2, [], now + 5000) == []                                      # closed → dropped silently


def test_flicker_regression_one_alert_at_most_one_invalidation():
    """Live demo 2026-11-25: contracts oscillating around the threshold produced 47 alerts in 40 s."""
    e = AlertEngine()
    now = 1_000_000.0
    kinds = []
    for i in range(0, 600, 2):                                                 # 10 min, 2-s cycles, flapping
        q = [_c()] if (i // 6) % 2 == 0 else []
        kinds += [n.kind for n in _run(e, q, now + i)]
    assert kinds.count("opportunity") <= 1 and kinds.count("opportunity_invalid") <= 1
    # a later genuine re-qualification within the cooldown stays silent
    kinds2 = [n.kind for t in range(700, 760, 5) for n in _run(e, [_c()], now + t)]
    assert kinds2.count("opportunity") == 0


def test_event_grouping_and_hourly_cap():
    e = AlertEngine()
    now = 1_000_000.0
    cands = [_c("E1-A", "E1", cons=0.03), _c("E1-B", "E1", cons=0.05), _c("E1-C", "E1", cons=0.04)]
    _run(e, cands, now)
    out = _run(e, cands, now + 25)
    assert len(out) == 1 and out[0].data["ticker"] == "E1-B" and set(out[0].data["related"]) == {"E1-A", "E1-C"}
    assert "not independent" in out[0].body
    cfg = dict(CFG, hourly_limit=2, confirm_s=0)
    e2 = AlertEngine()
    kinds = [n.kind for i in range(4) for n in _run(e2, [_c(f"T{i}", f"E{i}")], now + i, cfg)]
    assert kinds.count("opportunity") == 2 and kinds.count("risk") == 1 and e2.suppressed["hourly_limit"] == 2


def test_presets_and_categories_filter_only():
    assert qualifies(_c(cons=0.015), PRESETS["exploratory"], CFG["categories"], MON)
    assert not qualifies(_c(cons=0.015), PRESETS["balanced"], CFG["categories"], MON)
    assert not qualifies(_c(cautions=["longshot"]), PRESETS["conservative"], CFG["categories"], MON)
    assert not qualifies(_c(tier="WATCHLIST", gap=0.2), PRESETS["exploratory"], CFG["categories"], MON)  # off by default
    cats = dict(CFG["categories"], watchlist=True)
    assert qualifies(_c(tier="WATCHLIST", gap=0.2), PRESETS["exploratory"], cats, MON)
    assert not qualifies(_c(tier="NO_TRADE"), PRESETS["exploratory"], cats, MON)
    assert not qualifies(_c(), PRESETS["exploratory"], CFG["categories"], {"BTC"})


def _full(tier="EXPERIMENTAL", **kw):
    c = dict(_c(tier=tier), title="SOL price on Nov 25, 2026? — $250 or above", price=0.42, limit_price="0.43",
             p_win=0.51, p_win_conservative=0.49, break_even=0.45, ev_point=0.06, cons_ev=0.03, return_on_risk=0.071,
             fee_per_contract=0.02, slippage=0.0, depth=120.0, spread=0.02, qty=50, max_loss=21.4,
             confidence={"level": "MEDIUM", "label": "MEDIUM — UNVALIDATED"},
             explanation={"summary": "SOL is near the strike; the model estimates YES above the executable price."},
             kalshi_url="https://kalshi.com/markets/kxsold/sol-price-abovebelow/kxsold-26nov2519",
             paper_status="Blocked — daily loss limit reached. Analysis and notifications remain active.",
             track_record="A-1.1 is unvalidated; its paper record is 337 settled")
    c.update(kw)
    return c


def test_alert_contains_every_required_field():
    n = format_alert(_full(), "opportunity", "http://localhost:3100")
    b = n.title + "\n" + n.body
    for needle in ("🚨 KALSHI QUANT — TOP OPPORTUNITY", "Asset: SOL", "Contract: SOL price on Nov 25, 2026? — $250 or above",
                   "Recommendation: BUY YES — EXPERIMENTAL", "Signal confidence: MEDIUM — EXPERIMENTAL / UNVALIDATED",
                   "Model win probability: 51.0%", "Conservative win probability: 49.0%", "Kalshi entry price: $0.42",
                   "Suggested maximum entry limit: $0.43", "Break-even probability after fees: 45.0%",
                   "Conservative net expected edge: +$0.03 per contract", "Available liquidity: 120 contracts",
                   "Spread: 2¢", "Time remaining: 30 minutes", "Hypothetical maximum position size: 50 contracts",
                   "Maximum potential loss: $21.40", "WHY THIS TRADE WAS FLAGGED", "Supporting:", "Opposing:",
                   "RECOMMENDATION", "Experimental BUY YES candidate at a limit of 43¢ or better. Current model estimates "
                   "positive net expected value, but statistical profitability has not been validated.",
                   "KALSHI CONTRACT LINK", "https://kalshi.com/markets/kxsold/sol-price-abovebelow/kxsold-26nov2519",
                   "select “SOL price on Nov 25, 2026? — $250 or above”", "MODEL TRACK RECORD",
                   "Paper: Blocked — daily loss limit"):
        assert needle in b, needle
    h = n.data["html"]
    assert '<a href="https://kalshi.com/markets/kxsold/sol-price-abovebelow/kxsold-26nov2519">Open on Kalshi</a>' in h
    assert "<b>WHY THIS TRADE WAS FLAGGED</b>" in h and "<b>MODEL TRACK RECORD</b>" in h and "<script" not in h


def test_watchlist_alert_is_explicitly_not_executable():
    w = format_alert(_full(tier="WATCHLIST", why="spread 9¢ > max 5¢", cons_ev=None, qty=None,
                           confidence={"level": "N/A", "label": "N/A — research watchlist (not executable)"}),
                     "watchlist", "http://x")
    assert "[WATCHLIST]" in w.title and "RESEARCH WATCHLIST — NOT EXECUTABLE" in w.body
    assert "Executable: NO — spread 9¢ > max 5¢" in w.body and "Research only — no trade" in w.body
    assert "Illustrative size" not in w.body and "Estimated net edge" not in w.body


def test_alert_without_verified_link_names_ticker():
    n = format_alert(_full(kalshi_url=None), "opportunity", "http://x")
    assert "No verified link — search Kalshi for KXSOLD-26NOV2519-T250" in n.body
    assert "<code>KXSOLD-26NOV2519-T250</code>" in n.data["html"]


def test_html_escaping_of_market_text():
    n = format_alert(_full(title="BTC <above> & below"), "opportunity", "http://x")
    assert "BTC &lt;above&gt; &amp; below" in n.data["html"]


def test_quiet_hours_wraparound():
    qh = {"enabled": True, "start": "23:00", "end": "07:00"}
    assert in_quiet_hours(qh, datetime(2026, 1, 1, 23, 30)) and in_quiet_hours(qh, datetime(2026, 1, 1, 6, 59))
    assert not in_quiet_hours(qh, datetime(2026, 1, 1, 12, 0))
    assert not in_quiet_hours(dict(qh, enabled=False), datetime(2026, 1, 1, 23, 30))


# ---------------------------------------------------------------- settings + secrets
def test_settings_validation_and_secret_handling(tmp_path):
    st = SettingsStore(tmp_path, env_telegram_token="ENVTOKEN123456", env_telegram_chat="")
    assert st.get()["notifications"]["sensitivity"] == "strict"
    with pytest.raises(ValueError):
        st.update({"notifications": {"sensitivity": "yolo"}})
    st.update({"notifications": {"sensitivity": "conservative"}, "bogus": 1, "paper_risk": {"event_usd": "50"}})
    st2 = SettingsStore(tmp_path)
    assert st2.get()["notifications"]["sensitivity"] == "conservative" and "bogus" not in st2.get()
    assert st2.get()["paper_risk"] == {"event_usd": "50"}
    assert st.secret("telegram_bot_token") == "ENVTOKEN123456"                    # .env fallback
    st.set_secrets(telegram_bot_token="123456:SECRET-TOKEN-ABCDEFG", telegram_chat_id="987654321")
    mode = stat.S_IMODE(os.stat(tmp_path / "secrets.json").st_mode)
    assert mode == 0o600
    pub = json.dumps(st.secrets_public())
    assert "SECRET-TOKEN" not in pub and "987654321" not in pub and st.secrets_public()["telegram"]["configured"]
    assert "SECRET" not in (tmp_path / "settings.json").read_text()
    st.set_secrets(telegram_bot_token="")                                          # clear → env fallback again
    assert st.secret("telegram_bot_token") == "ENVTOKEN123456"


# ---------------------------------------------------------------- notifier routing / delivery
def test_notifier_routing_quiet_hours_and_telegram_payload():
    sent = []

    def handler(req: httpx.Request):
        sent.append((str(req.url), json.loads(req.content)))
        return httpx.Response(200, json={"ok": True})

    async def go():
        nt = Notifier("TOKEN", "42", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                      discord_url="https://discord.com/api/webhooks/x/y")
        nt.router = lambda n: (None, "category disabled") if n.kind == "news" else \
            (({"inapp"}, "quiet hours: in-app only") if n.kind == "market_move" else ({"inapp", "telegram"}, None))
        assert not await nt.send(Notification("news", "n", "b", dedupe_key="k1"))
        assert await nt.send(Notification("market_move", "m", "b", dedupe_key="k2"))
        assert await nt.send(Notification("opportunity", "o <b>", "x & y\nOpen: http://h/i", dedupe_key="k3",
                                          data={"link": "http://h/i"}))
        await asyncio.sleep(0.05)
        r = await nt.test(["inapp", "telegram", "discord"], "http://localhost:3100")
        return nt, r
    nt, r = asyncio.run(go())
    tg = [p for u, p in sent if "api.telegram.org" in u]
    assert len(tg) == 2 and tg[0]["parse_mode"] == "HTML" and "o &lt;b&gt;" in tg[0]["text"] and "x &amp; y" in tg[0]["text"]
    assert '<a href="http://h/i">' in tg[0]["text"]
    assert all(p["chat_id"] == "42" for p in tg)
    assert r["telegram"]["ok"] and r["discord"]["ok"] and r["inapp"]["ok"]
    assert [n.kind for n in nt.recent][:3] == ["test", "opportunity", "market_move"]
    assert nt.recent[2].data["channels"] == ["inapp"]                               # quiet hours honoured


# ---------------------------------------------------------------- analysis
def _ticks(prices, start=1_700_000_000_000):
    return [(start + i * 60_000, float(p)) for i, p in enumerate(prices)]


def test_conditions_calm_trending_illiquid():
    rng = np.random.default_rng(0)
    calm = 100 * np.exp(np.cumsum(rng.normal(0, 0.0005, 240)))
    ts, c = AN.minute_closes(_ticks(calm))
    pf = AN.price_features(ts, c)
    states, obs = AN.classify_conditions(pf, {"markets": 5, "near_money": 3, "near_money_median_spread": 0.01}, None, None)
    assert "calm" in states and obs
    trend = np.r_[calm, calm[-1] * np.exp(np.cumsum(np.full(20, 0.002)))]
    ts, c = AN.minute_closes(_ticks(trend))
    pf = AN.price_features(ts, c)
    states, _ = AN.classify_conditions(pf, {"markets": 5, "near_money": 0}, None, None)
    assert "trending up" in states and "illiquid" in states
    assert AN.price_features(*AN.minute_closes(_ticks(calm[:10])))["insufficient"]


def test_cross_asset_corr_and_flow():
    rng = np.random.default_rng(1)
    base = np.cumsum(rng.normal(0, 1, 200))
    a = 100 * np.exp(0.001 * base)
    b = 50 * np.exp(0.001 * (base + rng.normal(0, 0.1, 200)))
    sa, sb = AN.minute_closes(_ticks(a)), AN.minute_closes(_ticks(b))
    cc = AN.cross_asset_corr({"BTC": sa, "ETH": sb}, 120)
    assert cc["pairs"]["BTC-ETH"] > 0.9
    f = AN.flow_features([(1000_000, 0.5, "10", "yes"), (1000_000, 0.5, "30", "no")], now_s=1000.0)
    assert f["pressure"] == pytest.approx(-0.5)


# ---------------------------------------------------------------- paper analytics
def test_paper_analytics_equity_drawdown_and_attribution():
    from kqt.paper.analytics import A11_LIVE_MS, analytics
    t0 = A11_LIVE_MS + 1000
    pos = [
        {"ticker": "A", "side": "yes", "asset": "BTC", "status": "settled", "realized_pnl": "10", "fees": "1", "cost": "50",
         "opened_ts_ms": t0, "closed_ts_ms": t0 + 1, "close_time": "2026-11-24T10:00:00Z"},
        {"ticker": "B", "side": "no", "asset": "SOL", "status": "settled", "realized_pnl": "-30", "fees": "1", "cost": "30",
         "opened_ts_ms": A11_LIVE_MS - 5000, "closed_ts_ms": t0 + 2, "close_time": "2026-11-24T11:00:00Z"},
        {"ticker": "C", "side": "yes", "asset": "SOL", "status": "settled", "realized_pnl": "5", "fees": "1", "cost": "20",
         "opened_ts_ms": t0, "closed_ts_ms": t0 + 3, "close_time": "2026-11-24T11:00:00Z"},
        {"ticker": "D", "side": "yes", "asset": "ETH", "status": "open", "cost": "12", "fees": "0.2", "opened_ts_ms": t0},
    ]
    orders = [{"ticker": "A", "side": "yes", "filled_qty": "10", "avg_price": "0.85", "status": "filled"},
              {"ticker": "B", "side": "no", "filled_qty": "10", "avg_price": "0.20", "status": "filled"},
              {"ticker": "X", "side": "no", "filled_qty": "0", "status": "rejected", "reject_reason": "risk: cap"}]
    r = analytics(pos, orders, 1000.0, {"EV": "12"}, {("D", "yes"): 1.5})
    s = r["summary"]
    assert s["realized_pnl"] == -15 and s["settled"] == 3 and s["open"] == 1 and s["max_drawdown"] == 30
    assert s["capital_at_risk"] == 12 and s["unrealized_mid"] == 1.5 and s["profit_factor"] == 0.5
    assert [x[1] for x in r["equity_curve"]] == [1010, 980, 985] and r["drawdown_curve"][-1][1] == -25
    assert r["by_version"]["A-1.0"]["n"] == 1 and r["by_version"]["A-1.1"]["n"] == 2
    assert r["by_entry_price"]["≥0.70"]["pnl"] == 10 and r["by_entry_price"]["<0.30"]["pnl"] == -30
    assert r["orders"]["by_status"] == {"filled": 2, "rejected": 1} and r["orders"]["top_reject_reasons"][0][0] == "risk"
    assert r["exposure"]["by_asset"] == {"ETH": 12.0}


def test_watchlist_states_real_blocking_reason():
    r = classify(_d("NO_TRADE", p=0.30, reasons=["daily loss limit reached (250.00 ≥ 200.00)"]), mid=0.20, spread=0.01,
                 book_age_s=1, validated=set())
    assert r["tier"] == "WATCHLIST" and "daily loss limit" in r["why"] and "no side clears" not in r["why"]
    assert not r["checks"]["risk"]


# ---------------------------------------------------------------- daily-operation additions
def test_invalid_and_expired_alerts_state_reasons():
    e = AlertEngine()
    now = 1_000_000.0
    _run(e, [_c()], now)
    _run(e, [_c()], now + 25)
    out = _run(e, [_c(spread=0.20)], now + 30 + 61)
    assert out[0].kind == "opportunity_invalid" and "spread 20¢ above 5¢" in out[0].body
    e2 = AlertEngine()
    _run(e2, [_c(secs=1800)], now)
    _run(e2, [_c(secs=1800)], now + 25)
    out = _run(e2, [_c(secs=500)], now + 30)                      # under balanced 10-min window: immediate EXPIRED
    assert [n.kind for n in out] == ["opportunity_expired"] and "EXPIRING" in out[0].body
    e3 = AlertEngine()                                               # dropped from candidates: engine reason used
    _run(e3, [_c()], now)
    _run(e3, [_c()], now + 25)
    out = e3.evaluate([], CFG, PRESETS["balanced"], MON, "http://x", now + 100,
                      engine_reason={"KXSOLD-26NOV2519-T250": "spread 0.12 > max 0.10"})
    assert out[0].kind == "opportunity_invalid" and "spread 0.12 > max 0.10" in out[0].body


def test_experimental_alert_shows_track_record():
    n = format_alert(dict(_c(), track_record="A-1.1 is unvalidated; its paper record is 337 settled, realized $-100.00"),
                     "opportunity", "http://x")
    assert "MODEL TRACK RECORD" in n.body and "A-1.1 is unvalidated" in n.body


def test_mute_routes_to_inapp_only_except_critical(tmp_path):
    import time as _t
    from types import SimpleNamespace
    from kqt.service import Terminal
    st = SettingsStore(tmp_path)
    st.update({"notifications": {"muted_until": _t.time() + 600}})
    fake = SimpleNamespace(store=st)
    ch, note = Terminal._route(fake, Notification("opportunity", "t", "b", dedupe_key="x"))
    assert ch == {"inapp"} and note.startswith("muted")
    ch, _ = Terminal._route(fake, Notification("risk", "t", "b", dedupe_key="y", severity="critical"))
    assert "telegram" in ch


def test_telegram_bot_only_obeys_configured_chat(tmp_path):
    from types import SimpleNamespace
    from kqt.notify.telegram_bot import TelegramBot
    st = SettingsStore(tmp_path)
    st.set_secrets(telegram_bot_token="123:abc", telegram_chat_id="42")
    sent, audit = [], []
    term = SimpleNamespace(store=st, archiver=SimpleNamespace(put=lambda tb, r: audit.append(r)),
                           notifier=SimpleNamespace(recent=[]), classes={}, markets={}, decisions={})
    bot = TelegramBot(term)

    async def fake_reply(token, cid, text):
        sent.append((cid, text))
    bot.reply = fake_reply
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 999, "first_name": "stranger"}, "text": "/sensitivity exploratory"}))
    assert st.data["notifications"]["sensitivity"] == "strict" and sent == [] and bot.ignored == 1
    assert "999" in bot.seen_chats                                   # visible to "Detect my chat" only
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 42}, "text": "/sensitivity exploratory"}))
    assert st.data["notifications"]["sensitivity"] == "exploratory" and sent[-1][0] == "42"
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 42}, "text": "/watchlist on"}))
    assert st.data["notifications"]["categories"]["watchlist"] is True
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 42}, "text": "/mute 30"}))
    assert st.data["notifications"]["muted_until"] > 0
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 42}, "text": "/top"}))
    assert "NO TRADE" in sent[-1][1]
    asyncio.run(bot.handle("123:abc", {"chat": {"id": 42}, "text": "/trade KX-1 yes"}))
    assert sent[-1][1].startswith("Unknown command")                 # no trading commands exist
    assert {a["data"]["cmd"] for a in audit} >= {"/sensitivity", "/watchlist", "/mute", "/top"}


# ---------------------------------------------------------------- Kalshi links + confidence
def test_kalshi_links_match_browser_verified_canonical_urls():
    from kqt.kalshi.links import kalshi_event_url, series_slug
    # verified in a real browser 2026-11-27 (titles from the Kalshi series API)
    assert kalshi_event_url("KXBTCD", "KXBTCD-26NOV2718", "Bitcoin price Above/below") == \
        "https://kalshi.com/markets/kxbtcd/bitcoin-price-abovebelow/kxbtcd-26nov2718"
    assert kalshi_event_url("KXBTC", "KXBTC-26NOV2718", "Bitcoin range") == \
        "https://kalshi.com/markets/kxbtc/bitcoin-range/kxbtc-26nov2718"
    assert kalshi_event_url("KXHYPED", "KXHYPED-26NOV2718", "Hype Directional") == \
        "https://kalshi.com/markets/kxhyped/hype-directional/kxhyped-26nov2718"
    assert kalshi_event_url("KXSOLE", "KXSOLE-26NOV2718", "SOL Range") == \
        "https://kalshi.com/markets/kxsole/sol-range/kxsole-26nov2718"
    assert series_slug("XRP Price above/below", "KXXRPD") == "xrp-price-abovebelow"
    assert kalshi_event_url("KXBTCD", "KXETHD-26NOV2718", "x") is None          # identifiers must belong together
    assert kalshi_event_url(None, "KXBTCD-26NOV2718") is None
    assert kalshi_event_url("KXBTCD", "KXBTCD-26NOV2718") == \
        "https://kalshi.com/markets/kxbtcd/kxbtcd/kxbtcd-26nov2718"               # no title → kalshi.com canonicalizes


GOOD = dict(uncertainty=0.015, members={"a": 0.50, "b": 0.51, "c": 0.52}, book_age_s=2, bench_age_s=0.8, spread=0.01,
            depth=200, qty=50, cons_edge=0.04, side_price=0.82, secs_to_close=1800, news_risk={}, states=["calm"])
OOS_XRP = {"beta_fresh": {"point": 0.53, "lo": 0.29, "hi": 0.78}, "selection": {"realized_edge_ci": {"lo": -0.035, "hi": 0.003}}}
OOS_BTC = {"beta_fresh": {"point": 0.08, "lo": -0.09, "hi": 0.26}, "selection": {"realized_edge_ci": {"lo": -0.028, "hi": -0.002}}}
OOS_POS = {"beta_fresh": {"point": 0.6, "lo": 0.3, "hi": 0.9}, "selection": {"realized_edge_ci": {"lo": 0.01, "hi": 0.03}}}


def test_confidence_criteria_and_out_of_sample_caps():
    from kqt.confidence import assess
    hi = assess(**GOOD, oos=OOS_POS)
    assert hi["raw_level"] == "HIGH" and hi["level"] == "HIGH" and hi["label"] == "HIGH — UNVALIDATED"
    assert {c["name"] for c in hi["criteria"]} >= {"uncertainty", "agreement", "freshness", "spread", "liquidity", "margin"}
    assert assess(**GOOD, oos=OOS_XRP)["level"] == "MEDIUM"                      # capped by OOS record
    assert assess(**GOOD, oos=OOS_BTC)["level"] == "LOW"
    assert assess(**GOOD, oos=None)["level"] == "INSUFFICIENT DATA"
    bad = dict(GOOD, uncertainty=0.12, spread=0.06, depth=5, book_age_s=45, side_price=0.30, secs_to_close=300,
               news_risk={"elevated": True}, states=["volatile"], members={"a": 0.3, "b": 0.45})
    lo = assess(**bad, oos=OOS_POS)
    assert lo["level"] == "LOW" and lo["score"] < 0
    assert assess(**dict(GOOD, uncertainty=None), oos=OOS_POS)["level"] == "INSUFFICIENT DATA"


def test_explanation_has_supporting_and_opposing_factors():
    from types import SimpleNamespace
    from kqt.config import Asset
    from kqt.explain import explain
    m = SimpleNamespace(asset=Asset.BTC, strike_type="greater", floor_strike="95000", cap_strike=None)
    e = explain(m=m, side="yes", p_side=0.51, price=0.42, break_even=0.45, spot=95100.0, sigma_dist=0.3, spread=0.02,
                depth=120, uncertainty=0.02, confidence={"cap": "model showed no reliable information beyond the price"},
                states=["calm"], news_risk={}, tier="EXPERIMENTAL", exec_status="Blocked — daily loss limit")
    t = e["summary"]
    assert "above 95000" in t and "51.0%" in t and "42.0%" in t and "higher than" in t
    e2 = explain(m=m, side="yes", p_side=0.9975, price=0.97, break_even=0.9724, spot=None, sigma_dist=None, spread=None,
                 depth=None, uncertainty=None, confidence=None, states=None, news_risk=None, tier="EXPERIMENTAL", exec_status="")
    assert "99.8%" in e2["summary"] and "100%" not in e2["summary"]
    assert any("break-even" in x for x in e["supporting"]) and any("longshot" in x for x in e["opposing"])
    assert any("no information beyond the market price" in x for x in e["opposing"])
    assert "not demonstrated consistent profitability" in t and "AI" not in t


# ---------------------------------------------------------------- US Eastern display
def test_eastern_time_display_handles_est_and_edt():
    from datetime import datetime, timezone
    from kqt.timefmt import et_date, et_hm, et_time
    winter = datetime(2026, 11, 28, 2, 0, tzinfo=timezone.utc).timestamp()     # EST = UTC−5
    summer = datetime(2026, 7, 1, 2, 0, tzinfo=timezone.utc).timestamp()       # EDT = UTC−4
    assert et_time(winter) == "9:00 PM ET" and et_date(winter) == "2026-11-27" and et_hm(winter) == "21:00"
    assert et_time(summer) == "10:00 PM ET"


def test_alerts_and_analytics_use_eastern_time():
    from datetime import datetime, timezone
    from kqt.paper.analytics import A11_LIVE_MS, analytics
    c = _full(close_ts=datetime(2026, 11, 28, 2, 0, tzinfo=timezone.utc).timestamp(), snapshot_ts=1_795_800_000.0)
    n = format_alert(c, "opportunity", "http://x")
    assert "(closes 9:00 PM ET)" in n.body and " ET" in n.body.split("Snapshot")[1] and "UTC" not in n.body
    t = int(datetime(2026, 11, 28, 2, 0, tzinfo=timezone.utc).timestamp() * 1000)
    r = analytics([{"ticker": "A", "side": "yes", "asset": "BTC", "status": "settled", "realized_pnl": "5", "fees": "0",
                    "cost": "10", "opened_ts_ms": A11_LIVE_MS + 1, "closed_ts_ms": t, "close_time": "2026-11-28T02:00:00Z"}],
                  [], 1000.0, {})
    assert r["daily_pnl"] == [["2026-11-27", 5.0]] and list(r["by_close_hour_et"]) == ["21:00"]



# ---------------------------------------------------------------- strict, high-selectivity alerts
STRICT = PRESETS["strict"]


def _strict(**kw):
    c = _full(asset="XRP", price=0.85, spread=0.01, depth=60, uncertainty=0.02, cons_ev=0.04, secs=1800,
              confidence={"level": "MEDIUM", "label": "MEDIUM — UNVALIDATED"}, asset_evidence=True, book_age_s=2,
              news_risk=False, states=["calm"], flow_against=False)
    c.update(kw)
    return c


def test_strict_filters_require_every_condition():
    from kqt.notify.alerts import disqualify_reason
    cats = DEFAULTS["notifications"]["categories"]
    assert disqualify_reason(_strict(), STRICT, cats, MON) is None
    bad = {"asset_evidence": False, "confidence": {"level": "LOW"}, "spread": 0.03, "depth": 10, "uncertainty": 0.05,
           "cons_ev": 0.02, "secs_to_close": 900, "book_age_s": 30, "news_risk": True, "states": ["volatile"],
           "flow_against": True, "cautions": ["longshot"]}
    for k, v in bad.items():
        assert disqualify_reason(_strict(**{k: v}), STRICT, cats, MON) is not None, k
    assert "out of sample" in disqualify_reason(_strict(asset="BTC", asset_evidence=False), STRICT, cats, MON)
    w = _strict(tier="WATCHLIST", gap=0.3)
    assert disqualify_reason(w, STRICT, cats, MON) is not None         # watchlist never pushed in strict


def test_one_alert_per_settlement_outcome_and_best_first_under_cap():
    from kqt.notify.alerts import rank_score
    cfg = dict(CFG, hourly_limit=1, confirm_s=0)
    e = AlertEngine()
    a = _strict(ticker="KXXRPD-26NOV2721-T2.10", event="KXXRPD-26NOV2721", cons_ev=0.035)
    b = _strict(ticker="KXXRP-26NOV2721-B2.12", event="KXXRP-26NOV2721", cons_ev=0.06)   # same asset + close time
    other = _strict(asset="HYPE", ticker="KXHYPED-26NOV2721-T60", event="KXHYPED-26NOV2721", cons_ev=0.09,
                    close_ts=1_000_000 + 3600)
    out = e.evaluate([a, b, other], cfg, STRICT, MON, "http://x", 1_000_000.0)
    opp = [n for n in out if n.kind == "opportunity"]
    assert len(opp) == 1 and opp[0].data["ticker"] == "KXHYPED-26NOV2721-T60"       # best-ranked wins the cap
    assert rank_score(other) > rank_score(b) > rank_score(a)
    e2 = AlertEngine()
    out = e2.evaluate([a, b], dict(cfg, hourly_limit=3), STRICT, MON, "http://x", 1_000_000.0)
    opp = [n for n in out if n.kind == "opportunity"]
    assert len(opp) == 1 and opp[0].data["ticker"] == "KXXRP-26NOV2721-B2.12" and opp[0].data["related"] == [a["ticker"]]


def test_nothing_qualifies_nothing_sent():
    e = AlertEngine()
    weak = [_strict(asset="BTC", asset_evidence=False), _strict(spread=0.05), _strict(confidence={"level": "LOW"})]
    assert e.evaluate(weak, dict(CFG, confirm_s=0), STRICT, MON, "http://x", 1_000_000.0) == []
    assert e.evaluate(weak, dict(CFG, confirm_s=0), STRICT, MON, "http://x", 1_000_060.0) == []


def test_default_push_routing_is_telegram_top_opportunities_only(tmp_path):
    from types import SimpleNamespace
    from kqt.service import Terminal
    st = SettingsStore(tmp_path)
    n = st.data["notifications"]
    assert n["sensitivity"] == "strict" and n["hourly_limit"] == 3 and n["channels"] == {
        "telegram": True, "browser": False, "discord": False}
    fake = SimpleNamespace(store=st)
    route = lambda kind, sev="info": Terminal._route(fake, Notification(kind, "t", "b", dedupe_key=kind + sev, severity=sev))[0]  # noqa: E731
    assert route("opportunity") == {"inapp", "telegram"}
    for kind in ("market_move", "news", "watchlist", "opportunity_invalid", "fill", "stale", "feed"):
        assert route(kind) in ({"inapp"}, None), kind                                  # dashboard only
    assert route("risk", "critical") == {"inapp", "telegram"}                         # critical warnings still pushed
    assert route("risk", "warn") == {"inapp"}
    st.update({"notifications": {"telegram_categories": {"news": True}}})
    assert route("news") == {"inapp", "telegram"}                                     # separately configurable


def test_best_and_confidence_commands(tmp_path):
    from types import SimpleNamespace
    from kqt.notify.telegram_bot import TelegramBot
    st = SettingsStore(tmp_path)
    term = SimpleNamespace(store=st, best_candidate=lambda: None)
    bot = TelegramBot(term)
    assert bot.dispatch("/best", []).startswith("No qualifying opportunities")
    c = bot.dispatch("/confidence", [])
    assert "≠ win probability" in c and "EXPERIMENTAL — UNVALIDATED" in c and "at most LOW" in c
    assert "strict" in bot.dispatch("/sensitivity", ["strict"]) and st.data["notifications"]["sensitivity"] == "strict"
