from decimal import Decimal

from kqt.kalshi.ws import SeqTracker
from kqt.marketdata.orderbook import OrderBook
from kqt.util import D

from .conftest import make_book


def test_yes_no_conversion(book):
    assert book.best_yes_bid() == Decimal("0.40")
    assert book.best_no_bid() == Decimal("0.58")
    assert book.best_yes_ask() == Decimal("0.42")   # 1 - best NO bid
    assert book.best_no_ask() == Decimal("0.60")    # 1 - best YES bid
    assert book.spread() == Decimal("0.02")


def test_decimal_parsing_subpenny():
    assert D("0.5650") == Decimal("0.5650")
    assert D("12.00") == Decimal("12")
    assert D(None) == 0


def test_walk_consumes_displayed_depth_only(book):
    est = book.walk("yes", Decimal("250"))
    # YES asks: 0.42 x100 (from NO bid 0.58), 0.43 x200 (from NO bid 0.57)
    assert est.filled == Decimal("250")
    assert est.cost == Decimal("100") * Decimal("0.42") + Decimal("150") * Decimal("0.43")
    big = book.walk("yes", Decimal("1000"))
    assert big.filled == Decimal("300") and not big.complete


def test_walk_respects_limit(book):
    est = book.walk("yes", Decimal("250"), limit_price=Decimal("0.42"))
    assert est.filled == Decimal("100")


def test_delta_apply_and_remove():
    b = make_book()
    b.apply_delta("yes", "0.41", "50")
    assert b.best_yes_bid() == Decimal("0.41")
    b.apply_delta("yes", "0.41", "-50")
    assert b.best_yes_bid() == Decimal("0.40")
    b.apply_delta("no", "0.58", "-100")
    assert b.best_yes_ask() == Decimal("0.43")


def test_empty_snapshot_is_one_sided():
    b = OrderBook("X")
    b.apply_snapshot([], [])
    assert b.synced and b.spread() is None and b.best_yes_ask() is None


def test_seq_tracker_detects_gap_and_new_sid():
    s = SeqTracker()
    assert s.check(1, 1) and s.check(1, 2)
    assert not s.check(1, 4)
    assert s.gaps == 1
    assert s.check(1, 5)
    assert s.check(2, 1)          # new subscription starts fresh
    assert s.check(1, 5)          # duplicate tolerated, not a gap
    assert s.check(None, None)
