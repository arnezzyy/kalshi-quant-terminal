"""Archive-side netting of order-book deltas (live books are unaffected and stay tick-exact).

Within each `window_ms` window, all deltas for one (ticker, side, price) are summed into a single row; zero
nets are dropped. Measured on live production data (2026-11-23): 1,000 ms windows cut archived rows ≈4.9×.

Replay guarantee: the archived book is exact at every window boundary. Rules that preserve this:
  * a new exchange snapshot for a ticker DISCARDS that ticker's pending window (the snapshot supersedes it);
  * a sequence gap discards everything pending (books are re-snapshotted);
  * pending rows are flushed BEFORE any locally taken anchor snapshot or focus_exit marker.
Each netted row carries the recv/exch time, seq and clock of its LAST contributing delta.
"""
from __future__ import annotations

from decimal import Decimal


class DeltaNetter:
    def __init__(self, window_ms: int = 1000):
        self.window_ms = window_ms
        self._pending: dict[tuple[str, str, str], dict] = {}
        self._window_start: int | None = None
        self.raw_in = 0
        self.rows_out = 0

    def add(self, ticker: str, sid, seq, clock, side: str, price: str, delta: str, exch_ts, recv_ts: int) -> list[dict]:
        """Add one raw delta; returns rows to archive if a window boundary was crossed."""
        self.raw_in += 1
        if self.window_ms <= 0:                       # netting disabled: pass through
            self.rows_out += 1
            return [self._row(ticker, sid, seq, clock, side, price, Decimal(delta), exch_ts, recv_ts)]
        out = []
        if self._window_start is not None and recv_ts >= self._window_start + self.window_ms:
            out = self.flush()
        if self._window_start is None:
            self._window_start = recv_ts - recv_ts % self.window_ms
        key = (ticker, side, str(price))
        p = self._pending.get(key)
        if p is None:
            self._pending[key] = {"ticker": ticker, "sid": sid, "seq": seq, "clock": clock, "side": side,
                                  "price": str(price), "net": Decimal(delta), "exch_ts_ms": exch_ts, "recv_ts_ms": recv_ts}
        else:
            p["net"] += Decimal(delta)
            p.update(sid=sid, seq=seq, clock=clock, exch_ts_ms=exch_ts, recv_ts_ms=recv_ts)
        return out

    def flush(self, ticker: str | None = None) -> list[dict]:
        if ticker is None:
            items, self._pending = list(self._pending.values()), {}
            self._window_start = None
        else:
            keys = [k for k in self._pending if k[0] == ticker]
            items = [self._pending.pop(k) for k in keys]
        rows = [self._row(p["ticker"], p["sid"], p["seq"], p["clock"], p["side"], p["price"], p["net"],
                          p["exch_ts_ms"], p["recv_ts_ms"]) for p in items if p["net"] != 0]
        rows.sort(key=lambda r: (r["recv_ts_ms"], r["seq"] or 0))
        self.rows_out += len(rows)
        return rows

    def discard(self, ticker: str | None = None) -> int:
        if ticker is None:
            n = len(self._pending)
            self._pending, self._window_start = {}, None
            return n
        keys = [k for k in self._pending if k[0] == ticker]
        for k in keys:
            del self._pending[k]
        return len(keys)

    @staticmethod
    def _row(ticker, sid, seq, clock, side, price, net: Decimal, exch_ts, recv_ts) -> dict:
        return {"ticker": ticker, "sid": sid, "seq": seq, "clock": clock, "side": side, "price": str(price),
                "delta": format(net.normalize(), "f"), "exch_ts_ms": exch_ts, "recv_ts_ms": recv_ts}

    def stats(self) -> dict:
        return {"window_ms": self.window_ms, "raw_in": self.raw_in, "rows_out": self.rows_out,
                "reduction": round(self.raw_in / self.rows_out, 2) if self.rows_out else None,
                "pending": len(self._pending)}
