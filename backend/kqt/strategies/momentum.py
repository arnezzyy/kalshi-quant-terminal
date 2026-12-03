"""Strategy E — short-horizon momentum / mean-reversion FEATURES (research only).

Stage 1 computes and archives the features so Stage 2 can test incremental out-of-sample value.
They have NO influence on probabilities or decisions until validated (validated=False).
"""
from __future__ import annotations

import math
import time

import numpy as np

from .base import StrategyOutput

VERSION = "E-1.0"


def features_from_minutes(minutes: np.ndarray, closes: np.ndarray, sigma_min: float | None,
                          ref_vwap: float | None = None) -> dict:
    f: dict = {}
    if len(closes) < 2:
        return f
    last = closes[-1]
    for h in (1, 3, 5, 15, 30):
        if len(closes) > h and minutes[-1] - minutes[-1 - h] == h:
            r = math.log(last / closes[-1 - h])
            f[f"ret_{h}m"] = r
            if sigma_min:
                f[f"zret_{h}m"] = r / (sigma_min * math.sqrt(h))
    for w in (5, 15):
        if len(closes) >= w + 5:
            ma = np.convolve(closes, np.ones(w) / w, mode="valid")
            f[f"ma{w}_slope_per_min"] = float((ma[-1] - ma[-5]) / 4 / last)
    if ref_vwap:
        f["vwap_dev"] = (last - ref_vwap) / ref_vwap
    if "ret_1m" in f and "ret_5m" in f:
        f["reversal_1m_vs_5m"] = -f["ret_1m"] * np.sign(f["ret_5m"])
    return f


def output(asset: str, feats: dict) -> StrategyOutput:
    return StrategyOutput(strategy="E_momentum", version=VERSION, ticker=None, prob_yes=None, uncertainty=None,
                          data_freshness_s=None, valid_until_ms=int((time.time() + 60) * 1000),
                          features={"asset": asset, **feats}, constraint={"influences_decisions": False},
                          explanation="Research features only; disabled for decisions until Stage-2 validation.")
