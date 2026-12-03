"""Official settlement-benchmark tracking (CF Benchmarks RTI via Kalshi `cfbenchmarks_value`).

Only ticks from the official feed are stored as `official`. Exchange prices are tracked separately in
`ReferencePrices` and are NEVER substituted for the official benchmark.
"""
from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass, field

from ..config import BENCHMARK_INDEX, Asset

INDEX_TO_ASSET = {v: k for k, v in BENCHMARK_INDEX.items()}


@dataclass
class BenchTick:
    index_id: str
    source_ts_ms: int
    value: float
    avg60: float | None
    avg60_window: int | None
    recv_ts_ms: int
    sending_ts_ms: int | None


@dataclass
class BenchmarkSeries:
    index_id: str
    ticks: deque = field(default_factory=lambda: deque(maxlen=60 * 60 * 8))  # ~8h of 1 Hz ticks

    def add(self, t: BenchTick) -> bool:
        if self.ticks and t.source_ts_ms <= self.ticks[-1].source_ts_ms:
            return False  # duplicate / out-of-order upstream timestamp
        self.ticks.append(t)
        return True

    @property
    def last(self) -> BenchTick | None:
        return self.ticks[-1] if self.ticks else None

    def staleness_s(self, now_s: float | None = None) -> float | None:
        if not self.ticks:
            return None
        return (now_s or time.time()) - self.ticks[-1].source_ts_ms / 1000.0

    def window(self, start_ms: int, end_ms: int) -> list[BenchTick]:
        return [t for t in self.ticks if start_ms < t.source_ts_ms <= end_ms]

    def values_since(self, since_ms: int) -> list[tuple[int, float]]:
        return [(t.source_ts_ms, t.value) for t in self.ticks if t.source_ts_ms >= since_ms]

    def settlement_window_partial(self, close_ts_ms: int, now_ms: int) -> tuple[float, int]:
        """Sum and count of observed whole-second ticks in [close-60s, min(now, close)).

        Convention VERIFIED 2026-11-23 against Kalshi's official expiration values for the 02:00 UTC hourly
        settlement (BTC 60795.47, ETH 1708.86, XRP 0.9182, HYPE 62.0510): the settlement value is the simple
        average of the 60 one-second RTI values at close-60s, close-59s, ..., close-1s (the close tick itself
        is EXCLUDED)."""
        start = close_ts_ms - 60_000
        end = min(now_ms + 1, close_ts_ms)
        obs = [t.value for t in self.ticks if start <= t.source_ts_ms < end and t.source_ts_ms % 1000 == 0]
        return float(sum(obs)), len(obs)


class BenchmarkStore:
    def __init__(self):
        self.series: dict[str, BenchmarkSeries] = {i: BenchmarkSeries(i) for i in BENCHMARK_INDEX.values()}
        self.available_indices: list[str] | None = None
        self.connected = False

    def for_asset(self, asset: Asset) -> BenchmarkSeries:
        return self.series[BENCHMARK_INDEX[asset]]

    def ingest_ws(self, frame: dict) -> BenchTick | None:
        msg = frame.get("msg") or {}
        idx = msg.get("index_id")
        if idx not in self.series:
            return None
        src_ts, value = None, None
        raw = msg.get("data")
        try:
            data = json.loads(raw) if isinstance(raw, str) else (raw or {})
            src_ts = int(data.get("time")) if data.get("time") is not None else None
            value = float(data["value"]) if data.get("value") is not None else None
        except (ValueError, KeyError, TypeError):
            pass
        if src_ts is None:
            src_ts = int(msg.get("received_at") or 0)
        avg = msg.get("avg_60s_data") or {}
        if value is None:
            return None
        tick = BenchTick(
            index_id=idx, source_ts_ms=src_ts, value=value,
            avg60=float(avg["value"]) if avg.get("value") is not None else None,
            avg60_window=avg.get("window_size"),
            recv_ts_ms=int(time.time() * 1000), sending_ts_ms=frame.get("sending_ts_ms"),
        )
        return tick if self.series[idx].add(tick) else None


@dataclass
class RefTick:
    source: str
    symbol: str
    ts_ms: int
    price: float
    recv_ts_ms: int


class ReferencePrices:
    """Exchange reference prices (e.g. Coinbase). Display / research only — never used as the settlement value."""

    def __init__(self):
        self.last: dict[tuple[str, Asset], RefTick] = {}
        self.history: dict[Asset, deque] = {a: deque(maxlen=20000) for a in Asset}
        # 1-minute bars from the trade stream: minute -> [price*size, size, close]
        self.bars: dict[Asset, dict[int, list[float]]] = {a: {} for a in Asset}

    def add(self, asset: Asset, tick: RefTick, size: float = 0.0) -> None:
        self.last[(tick.source, asset)] = tick
        self.history[asset].append(tick)
        m = tick.ts_ms // 60000
        b = self.bars[asset].setdefault(m, [0.0, 0.0, tick.price])
        b[0] += tick.price * size
        b[1] += size
        b[2] = tick.price
        if len(self.bars[asset]) > 400:
            for k in sorted(self.bars[asset])[:-300]:
                self.bars[asset].pop(k)

    def rolling_vwap(self, asset: Asset, window_min: int = 60) -> list[tuple[int, float]]:
        """Rolling VWAP over the trailing `window_min` minutes of streamed reference trades (reference only)."""
        bars = sorted(self.bars[asset].items())
        out, pv, v = [], 0.0, 0.0
        q: deque = deque()
        for m, (bpv, bv, _c) in bars:
            q.append((m, bpv, bv))
            pv += bpv
            v += bv
            while q and q[0][0] <= m - window_min:
                _, opv, ov = q.popleft()
                pv -= opv
                v -= ov
            if v > 0:
                out.append((m * 60, pv / v))
        return out
