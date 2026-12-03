"""End-to-end through the Terminal with network disabled: injected markets/books/benchmark ticks."""
import time
from decimal import Decimal

import numpy as np
import pytest

from kqt.config import Asset, Settings
from kqt.marketdata import volatility as V
from kqt.marketdata.benchmark import BenchTick
from kqt.service import Terminal

from .conftest import make_book, make_market


@pytest.fixture
def terminal(tmp_path):
    s = Settings(_env_file=None, kqt_database_url=f"sqlite:///{tmp_path}/t.db", kqt_paper_latency_ms=0,
                 kqt_min_net_edge=Decimal("0.01"))
    return Terminal(s, start_network=False)


def _feed_benchmark(t, value, n=120, age_s=0.5):
    now = time.time()
    ser = t.bench.for_asset(Asset.BTC)
    for i in range(n):
        ser.add(BenchTick("BRTI", int((now - age_s - (n - 1 - i)) * 1000), value, None, None, 0, None))


def _set_vol(t):
    t.vol[Asset.BTC] = V.VolEstimate(1000, 3e-4, 3e-4, None, None, 1.0, 1.0, 0.05, "official", 0.5)


async def test_signal_cycle_trades_and_archives(terminal):
    t = terminal
    t.store.update({"notifications": {"sensitivity": "balanced"}})   # BTC never qualifies under strict (no OOS evidence)
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    # cheap YES ask (0.30) on an at-the-money contract (fair ~0.5) => strong YES signal
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    d = t.decisions[m.ticker]
    assert d.action == "TRADE" and d.side == "yes", d.reasons
    assert 0.4 < d.prob_yes < 0.6
    import asyncio
    await asyncio.sleep(0.05)
    assert any(o.status in ("filled", "partial") for o in t.paper.orders.values())
    # alerts are debounced: nothing on first sight, one EXPERIMENTAL alert once it persists past confirm_s
    assert not any(n.kind == "opportunity" for n in t.notifier.recent)
    import time as _time
    assert t.classes[m.ticker]["tier"] == "EXPERIMENTAL"
    await t._run_alerts({m.ticker: t.classes[m.ticker]}, _time.time() + 25)
    opp = [n for n in t.notifier.recent if n.kind == "opportunity"]
    assert len(opp) == 1 and "EXPERIMENTAL" in opp[0].title and "has not been validated" in opp[0].body
    await t.archiver.flush()
    rep = t.integrity()
    assert rep["tables"]["decisions"] >= 1 and rep["tables"]["paper_orders"] == 1
    assert rep["tables"]["strategy_outputs"] >= 1
    insp = t.inspect(m.ticker)
    assert {s["strategy"] for s in insp["strategies"]} >= {"A_digital", "B_mispricing", "D_microstructure", "E_momentum"}


async def test_stale_benchmark_suppresses_everything(terminal):
    t = terminal
    m = make_market(floor="100.00")
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0, age_s=60)
    _set_vol(t)
    await t.run_signals()
    d = t.decisions[m.ticker]
    assert d.action == "NO_TRADE" and any("BENCHMARK_STALE" in r for r in d.reasons)
    assert not t.paper.orders


async def test_missing_benchmark_never_substituted_by_reference(terminal):
    from kqt.marketdata.benchmark import RefTick
    t = terminal
    m = make_market(floor="100.00")
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book()
    t.ref.add(Asset.BTC, RefTick("coinbase", "BTC-USD", int(time.time() * 1000), 100.0, int(time.time() * 1000)))
    _set_vol(t)
    await t.run_signals()
    d = t.decisions[m.ticker]
    assert d.prob_yes is None and any("BENCHMARK_UNAVAILABLE" in r for r in d.reasons)


async def test_kill_switch_endpoint_logic(terminal):
    t = terminal
    r = await t.set_kill_switch(True, "test")
    assert r["kill_switch"] and t.risk.kill_switch
    m = make_market(floor="100.00")
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    assert t.decisions[m.ticker].action == "NO_TRADE" and not t.paper.orders
    await t.set_kill_switch(False)
    assert not t.risk.kill_switch


async def test_settlement_uses_official_result_and_settles_paper(terminal):
    t = terminal
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    import asyncio
    await asyncio.sleep(0.05)
    assert t.paper.open_tickers() == {m.ticker}
    raw = dict(m.raw)
    raw.update({"result": "yes", "status": "finalized", "expiration_value": "100.37"})

    async def fake_get_market(ticker):
        return raw
    t.rest.get_market = fake_get_market
    await t._check_settlement(m.ticker)
    pos = t.paper.positions[(m.ticker, "yes")]
    assert pos.status == "settled" and pos.payout == pos.qty and pos.realized_pnl == pos.qty - pos.cost
    assert m.ticker in t._settled
    await t.archiver.flush()
    assert t.integrity()["tables"]["settlements"] == 1


def test_focus_set_picks_near_money_per_event_plus_open_positions(terminal):
    t = terminal
    t.focus_k = 2
    mids = {"T1": ("0.10", "0.88"), "T2": ("0.45", "0.53"), "T3": ("0.48", "0.50"), "T4": ("0.98", "0.00")}
    for name, (yb, nb) in mids.items():
        m = make_market(ticker=f"KXBTCD-X-{name}", event="KXBTCD-X")
        t.markets[m.ticker] = m
        t.books[m.ticker] = make_book(ticker=m.ticker, yes=((yb, "10"),), no=((nb, "10"),) if nb != "0.00" else ())
    focus = t.compute_focus()
    assert focus == {"KXBTCD-X-T2", "KXBTCD-X-T3"}          # 2 nearest the money; deep/one-sided excluded
    from kqt.paper.engine import PaperPosition
    t.paper.positions[("KXBTCD-X-T1", "yes")] = PaperPosition("KXBTCD-X-T1", "yes", "BTC", "KXBTCD-X", "")
    assert "KXBTCD-X-T1" in t.compute_focus()                 # open positions always recorded in full


async def test_restart_reloads_closed_markets_with_open_positions_and_settles(terminal):
    """Regression: after a restart, positions in markets that had already closed were never settled."""
    from kqt.paper.engine import PaperPosition
    from decimal import Decimal as Dm
    t = terminal
    m = make_market(ticker="KXETHD-26NOV2300-T1734.99", event="KXETHD-26NOV2300", close_in_s=-600, status="closed")
    t.paper.positions[(m.ticker, "yes")] = PaperPosition(m.ticker, "yes", "ETH", m.event_ticker, "", qty=Dm(95),
                                                         cost=Dm("25.00"), fees=Dm("1.25"))
    raw = dict(m.raw, result="no", status="finalized", expiration_value="1730.10")

    async def get_market(ticker):
        return raw

    async def empty(*a, **k):
        return []

    async def series(s):
        return {"fee_type": "quadratic", "fee_multiplier": 1}
    t.rest.get_market, t.rest.get_events, t.rest.get_series = get_market, empty, series

    async def set_markets(x):
        return None
    t.ws.set_markets = set_markets
    assert m.ticker not in t.markets                 # fresh process: market unknown
    await t.discover()
    assert m.ticker in t.markets                     # reloaded because a position is open
    await t._check_settlement(m.ticker)
    p = t.paper.positions[(m.ticker, "yes")]
    assert p.status == "settled" and p.payout == 0 and p.realized_pnl == Dm("-25.00")


async def test_shadow_model_is_logged_but_never_trades(terminal):
    t = terminal
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.48", "100"),), no=(("0.50", "100"),))   # fair market: champion NO TRADE
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    t.shadow_var_1m[Asset.BTC] = (3e-4 ** 2) * 60
    # an extreme shadow model that would scream "buy YES"
    t.shadow_cfg = {"mode": "shadow", "version": "A-2.0-test", "assets": {"BTC": {"stack": [3.0, 1.0, 1.0]}}}
    t.focus = {m.ticker}
    await t.run_signals()
    sp = t.shadow_probability(m, t.books[m.ticker])
    assert sp["p_shadow"] > 0.9                          # shadow disagrees strongly …
    assert t.decisions[m.ticker].action == "NO_TRADE"    # … but the champion decides
    t._write_summaries(force_heartbeat=True)
    import asyncio
    await asyncio.sleep(0.05)
    assert not t.paper.orders                            # shadow never reaches the paper engine
    await t.archiver.flush()
    from sqlalchemy import text
    with t.engine.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM strategy_outputs WHERE strategy='A2_shadow'")).scalar()
    assert n == 1


async def test_lifecycle_storm_coalesces_into_single_discovery(terminal):
    """Regression: ~200 'created' lifecycle messages per rollover each spawned a full discovery (429 storm)."""
    t = terminal
    calls = {"n": 0}

    async def fake_discover():
        calls["n"] += 1
        return []
    t.discover = fake_discover
    for i in range(200):
        await t._on_ws({"type": "market_lifecycle_v2", "msg": {"event_type": "created", "market_ticker": f"KXBTCD-X-T{i}",
                                                                "additional_metadata": {"event_ticker": "KXBTCD-26NOV2307"}}})
    import asyncio
    task = asyncio.create_task(t._discovery_loop())
    await asyncio.sleep(0.2)
    task.cancel()
    assert calls["n"] == 1                       # 200 requests → one discovery pass


async def test_failed_series_does_not_drop_its_markets(terminal):
    t = terminal
    m = make_market(ticker="KXBTCD-26NOV2307-T100", event="KXBTCD-26NOV2307", close_in_s=1800)
    t.markets[m.ticker] = m
    from kqt.kalshi.rest import KalshiAPIError

    async def series(s):
        return {"fee_type": "quadratic", "fee_multiplier": 1}

    async def events(**kw):
        raise KalshiAPIError(429, "too many requests")

    async def set_markets(x):
        return None
    t.rest.get_series, t.rest.get_events, t.ws.set_markets = series, events, set_markets
    failed = await t.discover()
    assert failed and m.ticker in t.markets      # 429 ≠ delisted: market kept


async def test_exchange_closed_state_is_surfaced(terminal):
    """Kalshi's weekly maintenance window lists no markets; the terminal must say so, not look broken."""
    import asyncio
    t = terminal
    calls = []

    async def fake_request(method, path, **kw):
        calls.append(path)
        return {"trading_active": state["active"]}
    state = {"active": False}
    t.rest._request = fake_request
    t.discovery_info = {"live_markets": 0}
    await t._check_exchange_open()
    await asyncio.sleep(0.01)
    assert t.exchange["trading_active"] is False and "inactive" in t.exchange["note"]
    assert t.status()["exchange"]["trading_active"] is False
    assert sum(n.title == "Kalshi exchange closed" for n in t.notifier.recent) == 1
    await t._check_exchange_open()                                  # still closed: no repeat notification
    await asyncio.sleep(0.01)
    assert sum(n.title == "Kalshi exchange closed" for n in t.notifier.recent) == 1
    t.discovery_info = {"live_markets": 12}                         # markets back → cleared without an API call
    n_calls = len(calls)
    await t._check_exchange_open()
    assert t.exchange["trading_active"] is True and len(calls) == n_calls


async def test_paused_auto_trade_records_but_never_orders(terminal):
    t = terminal
    t.store.update({"paper": {"auto_trade": False}})
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    assert t.decisions[m.ticker].action == "TRADE"                   # predictions still produced
    import asyncio
    await asyncio.sleep(0.05)
    assert not t.paper.orders                                        # but no paper entry
    assert t.paused_entries == 1 and t.status()["paper_auto_trade"] is False
    await t.run_signals()
    assert t.paused_entries == 1                                     # once per contract/side/hour
    await t.archiver.flush()
    from sqlalchemy import text
    with t.engine.connect() as c:
        rows = c.execute(text("SELECT data FROM strategy_outputs WHERE strategy='A1.1_unexecuted_signal'")).fetchall()
    assert len(rows) == 1 and "paused" in rows[0][0]


def test_test_terminal_never_touches_live_settings(terminal, tmp_path):
    from kqt.config import PROJECT_ROOT
    assert terminal.data_dir == tmp_path.resolve()
    assert terminal.store.path == tmp_path.resolve() / "settings.json"
    assert terminal.store.path != PROJECT_ROOT / "data" / "settings.json"


def _lose_today(t, amount="250"):
    """Simulated event: a settled paper position that closed today with a loss (trips the $200 daily limit)."""
    from kqt.paper.engine import PaperPosition
    pos = PaperPosition(ticker="KXSIM-LOSS", side="yes", asset="BTC", event_ticker="KXSIM", close_time="",
                        qty=Decimal("100"), cost=Decimal(amount), status="settled", payout=Decimal("0"),
                        realized_pnl=-Decimal(amount), closed_ts_ms=int(time.time() * 1000))
    t.paper.positions[(pos.ticker, pos.side)] = pos


async def test_daily_loss_limit_blocks_execution_but_not_signals_or_alerts(terminal):
    """Requirement: the paper daily loss limit stops simulated execution, NOT analysis / ranking / notifications."""
    import asyncio
    t = terminal
    t.store.update({"paper": {"auto_trade": True}, "notifications": {"sensitivity": "balanced"}})
    cap_before = t.risk.limits.daily_loss_cap
    _lose_today(t)
    assert t._paper_block_reason().startswith("daily loss limit reached")
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    d, sig, cls = t.decisions[m.ticker], t.signals[m.ticker], t.classes[m.ticker]
    # A. execution permission: blocked by the (unchanged) daily loss limit
    assert d.action == "NO_TRADE" and any(r.startswith("daily loss limit reached") for r in d.reasons)
    assert t.risk.limits.daily_loss_cap == cap_before
    # B. analysis: same market/data/model gates pass → experimental signal, execution status stated separately
    assert sig.action == "TRADE" and sig.side == "yes" and Decimal(sig.qty) > 0
    assert cls["tier"] == "EXPERIMENTAL" and cls["execution"]["permitted"] is False
    assert "daily loss limit" in cls["execution"]["blocked_by"][0]
    assert cls["checks"]["risk"] is True                               # NOT reported as a market/data/model failure
    await asyncio.sleep(0.05)
    assert not t.paper.orders                                          # no simulated order submitted
    await t._run_alerts({m.ticker: cls}, time.time() + 25)             # alert after the 20 s persistence check
    opp = [n for n in t.notifier.recent if n.kind == "opportunity"]
    assert len(opp) == 1 and "EXPERIMENTAL" in opp[0].title
    assert "daily loss limit" in opp[0].body and "Blocked" in opp[0].body
    # manual paper trade is also refused by the execution decision
    from kqt.api import app as A
    A.STATE["terminal"] = t
    r = await A.paper_trade(A.ManualPaper(ticker=m.ticker))
    assert r["accepted"] is False and not t.paper.orders
    await t.archiver.flush()
    from sqlalchemy import text
    with t.engine.connect() as c:
        rows = c.execute(text("SELECT data FROM strategy_outputs WHERE strategy='A1.1_unexecuted_signal'")).fetchall()
    assert len(rows) == 1 and "daily loss limit" in rows[0][0]


async def test_data_failure_is_not_masked_as_account_block(terminal):
    """A stale benchmark must stay a data failure even when the loss limit is also hit (no informational TRADE)."""
    t = terminal
    _lose_today(t)
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0, age_s=30)                               # stale official benchmark
    _set_vol(t)
    await t.run_signals()
    sig, cls = t.signals[m.ticker], t.classes[m.ticker]
    assert sig.action == "NO_TRADE" and any("BENCHMARK" in r for r in sig.reasons)
    assert cls["tier"] != "EXPERIMENTAL" and cls["checks"]["benchmark"] is False


async def test_telegram_commands_with_loss_limit_reached(terminal):
    from kqt.notify.telegram_bot import TelegramBot
    t = terminal
    _lose_today(t)
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    bot = TelegramBot(t)
    st = bot.dispatch("/status", [])
    for sec in ("MARKET SCANNER", "NOTIFICATIONS", "PAPER EXECUTION", "DAILY LOSS LIMIT", "RESEARCH VALIDATION"):
        assert sec in st, sec
    assert "REACHED" in st and "analysis &amp; alerts continue" in st and "Real-money trading: DISABLED" in st
    top = bot.dispatch("/top", [])
    assert "EXPERIMENTAL YES" in top and "UNVALIDATED" in top and m.ticker in top and "kalshi.com/markets/" in top
    why = bot.dispatch("/why", [m.ticker.lower()])
    assert "TOP OPPORTUNITY" in why and "Paper:" in why and "daily loss limit" in why
    assert "CONFIDENCE CRITERIA" in why and "kalshi.com/markets/" in why
    assert "Unknown" in bot.dispatch("/why", ["KX-NOPE"])
    lim_before = t.risk.limits.daily_loss_cap
    assert "low" in bot.dispatch("/frequency", ["low"])
    assert t.store.data["notifications"]["cooldown_min"] == 30 and t.store.data["notifications"]["hourly_limit"] == 4
    assert t.risk.limits.daily_loss_cap == lim_before and not t.paper.orders


async def test_user_can_raise_and_lower_daily_loss_limit(terminal):
    from kqt.api import app as A
    t = terminal
    A.STATE["terminal"] = t
    assert t.risk.limits.daily_loss_cap == Decimal("200")
    r = A.settings_put({"paper_risk": {"daily_loss_usd": "1000"}})
    assert Decimal(r["paper_daily_loss_cap"]) == Decimal("1000") and t.risk.limits.daily_loss_cap == Decimal("1000")
    _lose_today(t, "250")                                            # $250 loss no longer blocks with a $1000 limit
    assert t._paper_block_reason() is None
    A.settings_put({"paper_risk": {"daily_loss_usd": "150"}})        # lowering works too
    assert t.risk.limits.daily_loss_cap == Decimal("150") and t._paper_block_reason().startswith("daily loss limit")
    import pytest as _p
    from fastapi import HTTPException
    with _p.raises(HTTPException):
        A.settings_put({"paper_risk": {"daily_loss_usd": "20000"}})   # above paper capital → rejected
    with _p.raises(HTTPException):
        A.settings_put({"paper_risk": {"daily_loss_usd": "-5"}})
    r = A.settings_put({"paper_risk": {"per_position_usd": "999"}})  # other caps stay tighten-only
    assert Decimal(r["paper_risk_effective"]["per_position_usd"]) == Decimal("25")
    A.settings_put({"paper_risk": {}})                               # empty → .env default restored
    assert t.risk.limits.daily_loss_cap == Decimal("200")
    from kqt.service import Terminal as _T                           # persists across restart
    A.settings_put({"paper_risk": {"daily_loss_usd": "1000"}})
    t2 = _T(t.s, start_network=False)
    assert t2.risk.limits.daily_loss_cap == Decimal("1000")



async def test_strict_mode_sends_nothing_for_btc_disagreement(terminal):
    """Default strict mode: a BTC model-vs-price disagreement (no out-of-sample advantage) is never pushed."""
    t = terminal
    assert t.store.data["notifications"]["sensitivity"] == "strict"
    m = make_market(floor="100.00", close_in_s=1800)
    t.markets[m.ticker] = m
    t.books[m.ticker] = make_book(yes=(("0.28", "100"),), no=(("0.70", "100"),))
    _feed_benchmark(t, 100.0)
    _set_vol(t)
    await t.run_signals()
    assert t.classes[m.ticker]["tier"] == "EXPERIMENTAL"           # analysed and ranked…
    await t._run_alerts({m.ticker: t.classes[m.ticker]}, time.time() + 25)
    assert not [n for n in t.notifier.recent if n.kind == "opportunity"]   # …but not pushed
    assert t.best_candidate() is None
    await t.archiver.flush()
    from sqlalchemy import text
    with t.engine.connect() as c:
        rows = c.execute(text("SELECT data FROM strategy_outputs WHERE strategy='alert_screen'")).fetchall()
    assert rows and '"qualified": false' in rows[0][0]            # rejected candidate recorded for research
