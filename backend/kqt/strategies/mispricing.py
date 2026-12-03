"""Strategy B — market-price mispricing: model fair probability vs Kalshi EXECUTABLE prices.

Stage 1: fair value = Strategy A ensemble (equal weights). Options-implied volatility (Deribit DVOL, public,
BTC/ETH only) is collected as a FEATURE and compared with realized hourly vol; it is not blended into the
fair value until Stage 2 calibration demonstrates value.
"""
from __future__ import annotations

import logging
import math
import time

import httpx

from ..marketdata.orderbook import OrderBook
from .base import StrategyOutput

log = logging.getLogger("kqt.strategy.b")
VERSION = "B-1.0"


def evaluate(ticker: str, prob_yes: float, unc: float, book: OrderBook, freshness_s: float | None,
             implied: dict | None = None) -> StrategyOutput:
    ya, na = book.best_yes_ask(), book.best_no_ask()
    mid = book.mid()
    feats = {
        "fair_yes": prob_yes, "uncertainty": unc,
        "yes_ask": None if ya is None else float(ya), "no_ask": None if na is None else float(na),
        "market_mid": None if mid is None else float(mid),
        "raw_edge_yes": None if ya is None else prob_yes - float(ya),
        "raw_edge_no": None if na is None else (1 - prob_yes) - float(na),
        "model_minus_mid": None if mid is None else prob_yes - float(mid),
    }
    if implied:
        feats["implied"] = implied
    return StrategyOutput(
        strategy="B_mispricing", version=VERSION, ticker=ticker, prob_yes=prob_yes, uncertainty=unc,
        data_freshness_s=freshness_s, valid_until_ms=int((time.time() + 2) * 1000), features=feats,
        explanation=("Model fair YES {:.3f} ± {:.3f} vs executable YES ask {} / NO ask {} (pre-fee raw edges "
                     "{} / {}). Net-of-fee decision is made by the unified decision engine.").format(
            prob_yes, unc, ya, na,
            None if feats["raw_edge_yes"] is None else round(feats["raw_edge_yes"], 4),
            None if feats["raw_edge_no"] is None else round(feats["raw_edge_no"], 4)))


async def fetch_dvol(client: httpx.AsyncClient, currency: str) -> dict | None:
    """Deribit DVOL (30-day implied vol index, annualized %). Public endpoint."""
    end = int(time.time() * 1000)
    try:
        r = await client.get("https://www.deribit.com/api/v2/public/get_volatility_index_data",
                             params={"currency": currency, "start_timestamp": end - 3_600_000,
                                     "end_timestamp": end, "resolution": "60"}, timeout=10)
        r.raise_for_status()
        data = r.json()["result"]["data"]
        if not data:
            return None
        ts, _o, _h, _l, c = data[-1]
        ann = float(c) / 100.0
        return {"source": "deribit_dvol", "ts_ms": int(ts), "annualized": ann,
                "per_sqrt_s": ann / math.sqrt(365 * 24 * 3600)}
    except Exception as e:  # noqa: BLE001
        log.debug("dvol fetch failed: %r", e)
        return None
