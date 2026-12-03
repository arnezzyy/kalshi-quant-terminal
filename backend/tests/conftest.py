import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from kqt.config import Asset
from kqt.kalshi.models import market_from_api
from kqt.marketdata.orderbook import OrderBook
from kqt.risk.limits import RiskLimits, RiskManager

RULES = ("If the simple average of the sixty seconds of CF Benchmarks' Bitcoin Real-Time Index (BRTI) before "
         "5 PM EST is above 100.00 at 5 PM EST on Nov 23, 2026, then the market resolves to Yes.")


def make_market(ticker="KXBTCD-26NOV2317-T100", strike_type="greater", floor="100.00", cap=None,
                close_in_s=1800, status="active", rules=RULES, event="KXBTCD-26NOV2317"):
    close = datetime.now(timezone.utc) + timedelta(seconds=close_in_s)
    raw = {"ticker": ticker, "event_ticker": event, "status": status, "strike_type": strike_type,
           "floor_strike": None if floor is None else float(floor), "cap_strike": None if cap is None else float(cap),
           "close_time": close.isoformat().replace("+00:00", "Z"), "open_time": None,
           "yes_bid_dollars": "0.4000", "yes_ask_dollars": "0.4200", "no_bid_dollars": "0.5800",
           "no_ask_dollars": "0.6000", "last_price_dollars": "0.4100", "volume_fp": "100.00",
           "open_interest_fp": "50.00", "rules_primary": rules, "result": ""}
    return market_from_api(raw, Asset.BTC, event.split("-")[0])


def make_book(ticker="KXBTCD-26NOV2317-T100", yes=(("0.40", "100"), ("0.39", "200")),
              no=(("0.58", "100"), ("0.57", "200"))):
    b = OrderBook(ticker)
    b.apply_snapshot([list(x) for x in yes], [list(x) for x in no], clock=1)
    return b


def make_risk(capital="10000", **kw):
    d = dict(capital=Decimal(capital), per_position_pct=Decimal("0.0025"), per_position_usd=Decimal("25"),
             event_pct=Decimal("0.02"), event_usd=Decimal("200"), daily_loss_pct=Decimal("0.02"),
             daily_loss_usd=Decimal("200"), correlated_crypto_pct=Decimal("0.04"), no_open_within_s=90)
    d.update(kw)
    return RiskManager(RiskLimits(**d))


@pytest.fixture
def market():
    return make_market()


@pytest.fixture
def book():
    return make_book()
