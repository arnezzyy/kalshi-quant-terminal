from decimal import Decimal

from kqt.storage.db import Archiver, init_db, integrity_report, make_engine
from kqt.storage.replay import book_at


async def test_archive_and_replay_book(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path}/t.db")
    init_db(eng)
    a = Archiver(eng)
    a.put("book_snapshots", {"ticker": "T", "source": "ws_snapshot", "sid": 1, "seq": 1, "clock": 10,
                             "yes": [["0.40", "100"]], "no": [["0.58", "50"]], "recv_ts_ms": 1000})
    a.put("book_deltas", {"ticker": "T", "sid": 1, "seq": 2, "clock": 11, "side": "yes", "price": "0.41",
                          "delta": "20", "exch_ts_ms": 1100, "recv_ts_ms": 1100})
    a.put("book_deltas", {"ticker": "T", "sid": 1, "seq": 3, "clock": 12, "side": "no", "price": "0.58",
                          "delta": "-50", "exch_ts_ms": 1200, "recv_ts_ms": 1200})
    await a.flush()
    b, info = book_at(eng, "T", 1150)
    assert info["complete"] and info["deltas_applied"] == 1
    assert b.best_yes_bid() == Decimal("0.41") and b.best_yes_ask() == Decimal("0.42")
    b2, _ = book_at(eng, "T", 5000)
    assert b2.best_yes_ask() is None   # NO side emptied
    none, info3 = book_at(eng, "T", 500)
    assert none is None and not info3["complete"]


async def test_upsert_and_ignore_duplicates_and_integrity(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path}/t.db")
    init_db(eng)
    a = Archiver(eng)
    for _ in range(2):
        a.put("trades", {"trade_id": "x1", "ticker": "T", "yes_price": "0.5", "no_price": "0.5", "count": "1",
                         "taker_side": "yes", "exch_ts_ms": 1, "recv_ts_ms": 2})
        a.put("paper_orders", {"client_order_id": "c1", "decision_id": "d", "ticker": "T", "asset": "BTC",
                               "side": "yes", "qty": "1", "limit_price": "0.5", "status": "filled",
                               "filled_qty": "1", "avg_price": "0.5", "fees": "0.02", "reject_reason": None,
                               "simulated": True, "created_ts_ms": 1, "updated_ts_ms": 2, "data": {}})
    await a.flush()
    a.put("paper_fills", {"client_order_id": "ghost", "ticker": "T", "side": "yes", "qty": "1", "price": "0.5",
                          "fee": "0.02", "simulated": True, "ts_ms": 3})
    await a.flush()
    rep = integrity_report(eng)
    assert rep["tables"]["trades"] == 1 and rep["tables"]["paper_orders"] == 1
    checks = {c["name"]: c for c in rep["checks"]}
    assert checks["orphan_paper_fills"]["result"] == 1 and not checks["orphan_paper_fills"]["ok"]
    assert checks["paper_orders_all_simulated"]["ok"]
    assert a.errors == 0
