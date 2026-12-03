"""Kalshi trading fees.

VERIFIED (2026-11-23) against Kalshi's official "Fee Schedule for July 2026 – 7.7.26 Update"
(https://kalshi.com/docs/kalshi-fee-schedule.pdf) and the live series API:
  * Taker ("Trading Fees"):  fees = round up(M × 0.07 × C × P × (1−P)),   M default 1.
  * Maker ("Maker Fees"):    fees = round up(M × 0.0175 × C × P × (1−P)), M default 0 unless indicated.
  * "There is no settlement fee."
  * None of the hourly crypto series used here (KXBTCD, KXBTC, KXETHD, KXETH, KXSOLD, KXSOLE, KXSOL, KXXRPD,
    KXXRP, KXRIPPLE, KXHYPED, KXHYPE) is in the schedule's "Non-Standard Fees" list (only KXBTCY, KXBTCMAX150,
    KXETHY are) => taker M=1, maker M=0. The API agrees: fee_type=quadratic, fee_multiplier=1.
Rounding: the schedule text says the fee rounds up "such that the fee + positionCost is rounded to a centicent"
($0.0001), but its own General Trading Fees Table rounds to the cent (e.g. 1 contract @ $0.50 → $0.02;
100 @ $0.05 → $0.34). docs.kalshi.com/getting_started/fee_rounding resolves this by member type: balances
align to $0.0001 for direct members and $0.01 for non-direct members. Default here is $0.01, which reproduces
the official table exactly and is the conservative (higher-fee) choice. Set KQT_BALANCE_PRECISION=0.0001
for centicent alignment. Rounding-fee rebates are ignored (conservative).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..util import ONE, ZERO, ceil_to, floor_to

SIX_DP = Decimal("0.000001")


@dataclass(frozen=True)
class FeeModel:
    taker_coef: Decimal = Decimal("0.07")
    maker_coef: Decimal = Decimal("0.0175")
    multiplier: Decimal = Decimal("1")
    balance_precision: Decimal = Decimal("0.01")
    fee_type: str = "quadratic"

    def model_fee(self, count: Decimal, price: Decimal, maker: bool = False) -> Decimal:
        if self.fee_type == "flat":
            raise NotImplementedError("flat fee series not supported in Stage 1")
        coef = self.maker_coef if maker else self.taker_coef
        if maker and self.fee_type == "quadratic":
            return ZERO  # plain 'quadratic' series charge no maker fees (only *_with_maker_fees types do)
        return coef * self.multiplier * count * price * (ONE - price)

    def trade_fee(self, count: Decimal, price: Decimal, maker: bool = False) -> Decimal:
        return ceil_to(self.model_fee(count, price, maker), SIX_DP)

    def buy_cash_out(self, count: Decimal, price: Decimal, maker: bool = False) -> tuple[Decimal, Decimal]:
        """(total cash debited, effective fee incl. rounding fee) for buying `count` @ `price` in one fill.
        Conservative: no rebate of rounding overpayment."""
        revenue = -(count * price)
        tf = self.trade_fee(count, price, maker)
        aligned = floor_to(revenue - tf, self.balance_precision)
        total_out = -aligned
        return total_out, total_out - count * price

    def fill_cost_levels(self, levels: list[tuple[Decimal, Decimal]], maker: bool = False) -> tuple[Decimal, Decimal]:
        """Total cash out and total fees for ONE order that fills across several price levels.

        Each level is a separate exchange fill with its own trade fee (ceil to $0.000001), but Kalshi's per-order
        fee accumulator rebates rounding overpayment so the order's total converges to a single equivalent fill
        (docs: getting_started/fee_rounding). Hence balance-precision rounding is applied ONCE per order, to the
        summed cost + trade fees. (Earlier versions rounded per level, overstating fees by up to 1¢ per extra level.)
        """
        if not levels:
            return ZERO, ZERO
        revenue = sum((q * p for p, q in levels), ZERO)
        trade_fees = sum((self.trade_fee(q, p, maker) for p, q in levels), ZERO)
        total_out = -floor_to(-(revenue + trade_fees), self.balance_precision)
        return total_out, total_out - revenue

    def level_trade_fees(self, levels: list[tuple[Decimal, Decimal]], maker: bool = False) -> list[Decimal]:
        """Per-fill trade fees (pre balance rounding), used for the fill-level audit records."""
        return [self.trade_fee(q, p, maker) for p, q in levels]


def fee_model_for_series(series: dict | None, taker_coef: Decimal, maker_coef: Decimal,
                         balance_precision: Decimal, event: dict | None = None) -> FeeModel:
    ftype = (series or {}).get("fee_type") or "quadratic"
    mult = Decimal(str((series or {}).get("fee_multiplier") or 1))
    if event:
        if event.get("fee_type_override"):
            ftype = event["fee_type_override"]
        if event.get("fee_multiplier_override") is not None:
            mult = Decimal(str(event["fee_multiplier_override"]))
    maker = maker_coef
    if ftype == "quadratic_with_combo_maker_fees":
        maker = taker_coef * Decimal("0.5")
    return FeeModel(taker_coef, maker, mult, balance_precision,
                    "quadratic_maker" if ftype.startswith("quadratic_with") else ftype)
