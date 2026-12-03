import asyncio
from decimal import Decimal

import pytest

from kqt.decision.engine import EngineParams, decide
from kqt.decision.fees import FeeModel
from kqt.paper.engine import PaperEngine
from kqt.risk.limits import Exposure

from .conftest import make_book, make_market, make_risk


def setup(latency=0):
    risk = make_risk()
    pe = PaperEngine(lambda s: FeeModel(), risk, latency_ms=latency)
    m = make_market()
    b = make_book()
    d = decide(m, b, 0.65, 0.01, fees=FeeModel(), params=EngineParams(), risk=risk, exposure=pe.exposure(),
               benchmark_age_s=1.0)
    assert d.action == "TRADE"
    return pe, m, b, d, risk


async def test_paper_fill_uses_real_book_and_fees():
    pe, m, b, d, _ = setup()
    o = await pe.submit(d, m, lambda t: b, wait=True)
    assert o.status in ("filled", "partial") and o.simulated
    assert o.filled_qty > 0
    assert o.fees > 0
    pos = pe.positions[(m.ticker, "yes")]
    assert pos.cost == o.cash_out


async def test_duplicate_order_prevention():
    pe, m, b, d, _ = setup()
    o1 = await pe.submit(d, m, lambda t: b, wait=True)
    o2 = await pe.submit(d, m, lambda t: b, wait=True)   # same decision & within cooldown
    assert o2 is None
    assert len(pe.orders) == 1
    assert pe.make_client_order_id(d.id, d.ticker, "yes") == o1.client_order_id


async def test_partial_fill_when_book_thins_during_latency():
    pe, m, b, d, _ = setup(latency=50)
    task = asyncio.create_task(pe.submit(d, m, lambda t: b, wait=True))
    await asyncio.sleep(0.01)
    # someone else takes most of the 0.42 ask liquidity (NO bid at 0.58) during our latency
    b.apply_delta("no", "0.58", "-95")
    o = await task
    assert o.status == "partial"
    assert o.filled_qty == Decimal("5")
    assert "IOC" in o.reject_reason


async def test_rejected_when_price_moves_past_limit():
    pe, m, b, d, _ = setup(latency=50)
    task = asyncio.create_task(pe.submit(d, m, lambda t: b, wait=True))
    await asyncio.sleep(0.01)
    b.apply_snapshot([["0.40", "100"]], [["0.50", "100"]])   # YES ask now 0.50 > limit
    o = await task
    assert o.status == "rejected"


async def test_kill_switch_cancels_pending_and_blocks():
    pe, m, b, d, risk = setup(latency=200)
    o = await pe.submit(d, m, lambda t: b)
    risk.engage_kill_switch("test")
    n = pe.cancel_all_pending("emergency stop")
    assert n == 1 and o.status == "cancelled"
    await asyncio.sleep(0.25)
    assert o.status == "cancelled" and o.filled_qty == 0
    assert pe.can_enter("other", "yes")[0] is False


async def test_settlement_pnl():
    pe, m, b, d, _ = setup()
    o = await pe.submit(d, m, lambda t: b, wait=True)
    closed = pe.settle(m.ticker, "yes")
    assert len(closed) == 1
    p = closed[0]
    assert p.payout == p.qty
    assert p.realized_pnl == p.qty - p.cost
    assert Decimal(pe.summary()["realized_pnl"]) == p.realized_pnl
    # losing side
    pe2, m2, b2, d2, _ = setup()
    await pe2.submit(d2, m2, lambda t: b2, wait=True)
    p2 = pe2.settle(m2.ticker, "no")[0]
    assert p2.payout == 0 and p2.realized_pnl == -p2.cost


async def test_exposure_counts_positions():
    pe, m, b, d, _ = setup()
    await pe.submit(d, m, lambda t: b, wait=True)
    ex = pe.exposure()
    assert ex.by_event[m.event_ticker] > 0
    assert ex.total_crypto == ex.by_event[m.event_ticker]


async def test_restart_restores_positions_and_orders(tmp_path):
    from kqt.storage.db import Archiver, init_db, make_engine
    eng = make_engine(f"sqlite:///{tmp_path}/p.db")
    init_db(eng)
    arch = Archiver(eng)
    pe, m, b, d, risk = setup()
    pe.archiver = arch
    o = await pe.submit(d, m, lambda t: b, wait=True)
    await arch.flush()
    pe2 = PaperEngine(lambda s: FeeModel(), risk)
    pe2.load(eng)
    assert pe2.orders[o.client_order_id].event_ticker == m.event_ticker
    assert pe2.positions[(m.ticker, "yes")].cost == pe.positions[(m.ticker, "yes")].cost
    assert pe2.exposure().by_event[m.event_ticker] == pe.exposure().by_event[m.event_ticker]
