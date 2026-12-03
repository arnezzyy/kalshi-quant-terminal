from decimal import Decimal

import pytest

from kqt.decision.fees import FeeModel, fee_model_for_series


def test_quadratic_fee_model_value():
    f = FeeModel()
    # 0.07 * 10 * 0.5 * 0.5 = 0.175
    assert f.model_fee(Decimal(10), Decimal("0.50")) == Decimal("0.1750")
    assert f.trade_fee(Decimal(10), Decimal("0.50")) == Decimal("0.175000")


def test_trade_fee_rounds_up_to_six_dp():
    f = FeeModel()
    # 0.07*1*0.33*0.67 = 0.015477 exactly; 0.07*3*0.123*0.877=0.022652... -> ceil 6dp
    assert f.trade_fee(Decimal(3), Decimal("0.123")) == Decimal("0.022653")


def test_cent_aligned_cash_out_matches_docs_example():
    # docs fee_rounding: revenue -0.055, model fee 0.00363825 -> balance change -0.06
    f = FeeModel(balance_precision=Decimal("0.01"))
    tf = Decimal("0.003639")
    from kqt.util import floor_to
    aligned = floor_to(Decimal("-0.055") - tf, Decimal("0.01"))
    assert aligned == Decimal("-0.06")


def test_buy_cash_out_one_contract_at_50c():
    f = FeeModel()
    total, fee = f.buy_cash_out(Decimal(1), Decimal("0.50"))
    # model fee 0.0175 -> cash 0.5175 -> aligned to 0.52
    assert total == Decimal("0.52")
    assert fee == Decimal("0.02")


def test_fee_symmetric_and_zero_at_extremes():
    f = FeeModel()
    assert f.model_fee(Decimal(5), Decimal("0.2")) == f.model_fee(Decimal(5), Decimal("0.8"))
    assert f.model_fee(Decimal(5), Decimal("1")) == 0


def test_series_multiplier_and_event_override():
    fm = fee_model_for_series({"fee_type": "quadratic", "fee_multiplier": 1}, Decimal("0.07"), Decimal("0.0175"),
                              Decimal("0.01"), event={"fee_multiplier_override": 0.5})
    assert fm.multiplier == Decimal("0.5")
    assert fm.model_fee(Decimal(10), Decimal("0.5")) == Decimal("0.0875")


def test_plain_quadratic_has_no_maker_fee():
    assert FeeModel().model_fee(Decimal(10), Decimal("0.5"), maker=True) == 0


# Official "General Trading Fees Table", Kalshi Fee Schedule 7.7.26 (price, fee for 1, fee for 100 contracts)
OFFICIAL_TABLE = [("0.01", "0.01", "0.07"), ("0.05", "0.01", "0.34"), ("0.10", "0.01", "0.63"),
                  ("0.15", "0.01", "0.90"), ("0.20", "0.02", "1.12"), ("0.25", "0.02", "1.32"),
                  ("0.30", "0.02", "1.47"), ("0.35", "0.02", "1.60"), ("0.40", "0.02", "1.68"),
                  ("0.45", "0.02", "1.74"), ("0.50", "0.02", "1.75")]


@pytest.mark.parametrize("price,fee1,fee100", OFFICIAL_TABLE)
def test_matches_official_fee_schedule_table(price, fee1, fee100):
    f = FeeModel()  # defaults: taker 0.07, M=1, cent balance alignment
    P = Decimal(price)
    _, f1 = f.buy_cash_out(Decimal(1), P)
    _, f100 = f.buy_cash_out(Decimal(100), P)
    assert f1 == Decimal(fee1)
    assert f100 == Decimal(fee100)


def test_standard_series_have_no_maker_fee_and_taker_multiplier_one():
    fm = fee_model_for_series({"fee_type": "quadratic", "fee_multiplier": 1}, Decimal("0.07"), Decimal("0.0175"),
                              Decimal("0.01"))
    assert fm.multiplier == 1 and fm.model_fee(Decimal(100), Decimal("0.5"), maker=True) == 0


def test_multi_level_order_rounds_once_like_single_equivalent_fill():
    """Live paper order KXETHD-26NOV2223-T1724.99: 208 @ 0.08 + 76 @ 0.09. Per-level rounding gave $1.52;
    Kalshi's per-order fee accumulator converges to one rounding => $1.51."""
    f = FeeModel()
    total, fee = f.fill_cost_levels([(Decimal("0.08"), Decimal(208)), (Decimal("0.09"), Decimal(76))])
    assert fee == Decimal("1.51") and total == Decimal("24.99")
    # single level unchanged and equal to buy_cash_out
    assert f.fill_cost_levels([(Decimal("0.5"), Decimal(100))]) == f.buy_cash_out(Decimal(100), Decimal("0.5"))
    assert f.fill_cost_levels([]) == (0, 0)
