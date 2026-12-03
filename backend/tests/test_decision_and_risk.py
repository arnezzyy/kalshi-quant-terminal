from decimal import Decimal

from kqt.decision.engine import EngineParams, decide
from kqt.decision.fees import FeeModel
from kqt.risk.limits import Exposure

from .conftest import make_book, make_market, make_risk

P = EngineParams(min_net_edge=Decimal("0.01"))


def run(prob, unc=0.01, market=None, book=None, risk=None, exposure=None, bench_age=1.0, news=None):
    return decide(market or make_market(), book if book is not None else make_book(), prob, unc, fees=FeeModel(),
                  params=P, risk=risk or make_risk(), exposure=exposure or Exposure(), benchmark_age_s=bench_age,
                  news_risk=news)


def test_trade_yes_when_model_well_above_ask():
    d = run(0.60)
    assert d.action == "TRADE" and d.side == "yes"
    assert Decimal(d.entry_price) <= Decimal("0.43")
    # max loss within per-position cap (min(0.25% * 10000, $25) = $25)
    assert Decimal(d.max_loss) <= Decimal("25")


def test_trade_no_when_model_well_below_bid():
    d = run(0.20)
    assert d.action == "TRADE" and d.side == "no"


def test_no_trade_when_edge_inside_costs():
    # YES ask 0.42; fee ~0.017; prob 0.44 - 0.01 unc -> 0.43 < 0.42+0.017+0.01
    d = run(0.44)
    assert d.action == "NO_TRADE"
    assert d.reasons


def test_uncertainty_widens_no_trade_region():
    assert run(0.50, unc=0.01).action == "TRADE"
    assert run(0.50, unc=0.08).action == "NO_TRADE"


def test_spread_not_double_counted():
    # EV uses the executable ask directly: cons EV = p_c - (ask + fee), not minus spread again
    d = run(0.60, unc=0.0)
    y = d.yes
    all_in = Decimal(y.break_even_prob)
    assert Decimal(y.cons_ev_per_contract) == (Decimal("0.6") - all_in).quantize(Decimal("0.0001"))


def test_benchmark_missing_or_stale_suppresses():
    assert "BENCHMARK_UNAVAILABLE" in run(0.9, bench_age=None).reasons[0]
    d = run(0.9, bench_age=30)
    assert d.action == "NO_TRADE" and any("BENCHMARK_STALE" in r for r in d.reasons)


def test_unverified_rule_suppresses():
    m = make_market(rules="Some other index settles this.")
    d = run(0.9, market=m)
    assert d.action == "NO_TRADE" and any("rule unverified" in r for r in d.reasons)


def test_unsynced_book_and_wide_spread_suppress():
    b = make_book()
    b.invalidate()
    assert run(0.9, book=b).action == "NO_TRADE"
    wide = make_book(yes=(("0.20", "100"),), no=(("0.50", "100"),))   # yes ask 0.50, spread 0.30
    d = run(0.9, book=wide)
    assert d.action == "NO_TRADE" and any("spread" in r for r in d.reasons)


def test_near_settlement_blocks_new_entries():
    d = run(0.9, market=make_market(close_in_s=30))
    assert d.action == "NO_TRADE" and any("settlement" in r for r in d.reasons)


def test_kill_switch_blocks():
    r = make_risk()
    r.engage_kill_switch("test")
    d = run(0.9, risk=r)
    assert d.action == "NO_TRADE" and any("emergency stop" in x for x in d.reasons)


def test_event_cap_and_daily_loss():
    ex = Exposure(by_event={"KXBTCD-26NOV2317": Decimal("200")})
    assert run(0.9, exposure=ex).action == "NO_TRADE"
    ex2 = Exposure(realized_today=Decimal("-200"))
    d = run(0.9, exposure=ex2)
    assert d.action == "NO_TRADE" and any("daily loss" in x for x in d.reasons)


def test_dollar_cap_binds_before_pct_cap():
    r = make_risk(capital="1000000")  # 0.25% = $2500 but $25 dollar cap binds
    d = run(0.9, risk=r, book=make_book(no=(("0.58", "100000"),)))
    assert Decimal(d.max_loss) <= Decimal("25")


def test_news_block():
    d = run(0.9, news={"elevated": True, "block": True, "reason": "FOMC"})
    assert d.action == "NO_TRADE"


def test_min_depth_gate():
    thin = make_book(yes=(("0.40", "2"),), no=(("0.58", "2"),))
    d = run(0.9, book=thin)
    assert d.action == "NO_TRADE"


def test_ranking_prefers_higher_conservative_ev():
    a = run(0.70)
    b = run(0.55)
    assert a.rank_score > b.rank_score


def test_ev_uses_order_level_fee_rounding_on_multi_level_walk():
    # YES asks: 0.08 x208 (NO bid 0.92), 0.09 x76 (NO bid 0.91); big per-position room
    b = make_book(yes=(("0.05", "500"),), no=(("0.92", "208"), ("0.91", "76")))
    r = make_risk(per_position_usd=Decimal("1000"), event_usd=Decimal("1000"))
    d = run(0.30, unc=0.0, book=b, risk=r)
    y = d.yes
    assert y.qty == "284"
    assert Decimal(y.fees_total) == Decimal("1.51")          # not 1.52
    assert Decimal(y.cash_out) == Decimal("24.99")
    assert Decimal(y.break_even_prob) == (Decimal("24.99") / 284).quantize(Decimal("0.0001"))
    assert Decimal(y.cons_ev_per_contract) == (Decimal("0.3") - Decimal("24.99") / 284).quantize(Decimal("0.0001"))
