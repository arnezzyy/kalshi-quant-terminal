"""Historical order-book replay across SQLite + Parquet.

Anchor = latest snapshot at/before T (sources: ws_snapshot, rest, focus_enter, periodic). Deltas after the anchor
on the same subscription (sid) are applied in (recv_ts, seq) order. If the latest record before T is a
`focus_exit` marker, depth was not being recorded for that market at T: the result is `None` with
complete=False. Missing data is reported, never filled in.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.engine import Engine

from ..marketdata.orderbook import OrderBook
from .store import ArchiveStore

ANCHORS = {"ws_snapshot", "rest", "focus_enter", "periodic"}
LOOKBACK_MS = 6 * 3_600_000


def _levels(v):
    return json.loads(v) if isinstance(v, str) else (v or [])


def book_at(engine: Engine, ticker: str, ts_ms: int, root: Path | None = None) -> tuple[OrderBook | None, dict]:
    store = ArchiveStore(engine, root or Path("/nonexistent"))
    snaps = [r for r in store.iter_rows("book_snapshots", ts_ms - LOOKBACK_MS, ts_ms + 1,
                                        where=lambda r: r["ticker"] == ticker,
                                        sql_filter="AND ticker = :tk", params={"tk": ticker})]
    if not snaps:
        return None, {"complete": False, "reason": "no snapshot before ts"}
    snaps.sort(key=lambda r: (r["recv_ts_ms"], r["id"]))
    last = snaps[-1]
    if last["source"] == "focus_exit":
        return None, {"complete": False, "reason": "depth not recorded at ts (market outside focus set)"}
    anchor = next((s for s in reversed(snaps) if s["source"] in ANCHORS), None)
    if anchor is None:
        return None, {"complete": False, "reason": "no usable anchor"}
    b = OrderBook(ticker)
    b.apply_snapshot(_levels(anchor["yes"]), _levels(anchor["no"]), anchor["clock"], ts=anchor["recv_ts_ms"] / 1000)
    if anchor["source"] == "rest":
        return b, {"complete": True, "deltas_applied": 0, "source": "rest", "snapshot_ts_ms": anchor["recv_ts_ms"]}
    deltas = [r for r in store.iter_rows("book_deltas", anchor["recv_ts_ms"], ts_ms + 1,
                                         where=lambda r: r["ticker"] == ticker,
                                         sql_filter="AND ticker = :tk", params={"tk": ticker})]
    deltas.sort(key=lambda r: (r["recv_ts_ms"], r["seq"] if r["seq"] is not None else 0, r["id"]))
    complete, applied = True, 0
    last_clock = anchor["clock"]
    for d in deltas:
        if anchor["sid"] is not None and d["sid"] != anchor["sid"]:
            complete = False
            break
        if last_clock is not None and d["clock"] is not None and d["clock"] <= last_clock and \
                anchor["source"] != "ws_snapshot":
            continue              # already reflected in a locally-taken anchor
        b.apply_delta(d["side"], d["price"], d["delta"], d["clock"], ts=d["recv_ts_ms"] / 1000)
        last_clock = d["clock"] if d["clock"] is not None else last_clock
        applied += 1
    return b, {"complete": complete, "deltas_applied": applied, "snapshot_ts_ms": anchor["recv_ts_ms"],
               "anchor_source": anchor["source"]}


def replay_equal_check(engine: Engine, root: Path, table: str, hour_ms: int, tmp_parquet: Path,
                       sample: int = 3) -> None:
    """Rotation gate: the book rebuilt from the candidate Parquet file must equal the book rebuilt from SQLite
    for `sample` tickers (deltas of that hour applied to an empty book; any divergence raises)."""
    import pyarrow.parquet as pq
    from sqlalchemy import text

    from .rotation import HOUR_MS, VerificationError
    if table != "book_deltas":
        return
    pf = pq.ParquetFile(tmp_parquet)
    counts: dict[str, int] = {}
    for rb in pf.iter_batches(batch_size=100_000, columns=["ticker"]):
        for t in rb.column(0).to_pylist():
            counts[t] = counts.get(t, 0) + 1
    tickers = [t for t, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:sample]]
    for tk in tickers:
        from_pq, from_sql = OrderBook(tk), OrderBook(tk)
        from_pq.apply_snapshot([], [])
        from_sql.apply_snapshot([], [])
        rows_pq = []
        for rb in pf.iter_batches(batch_size=100_000, columns=["id", "ticker", "side", "price", "delta"]):
            rows_pq += [r for r in rb.to_pylist() if r["ticker"] == tk]
        for r in sorted(rows_pq, key=lambda r: r["id"]):
            from_pq.apply_delta(r["side"], r["price"], r["delta"])
        with engine.connect() as c:
            for r in c.execute(text("SELECT side, price, delta FROM book_deltas WHERE ticker=:t AND recv_ts_ms>=:lo "
                                    "AND recv_ts_ms<:hi ORDER BY id"), {"t": tk, "lo": hour_ms, "hi": hour_ms + HOUR_MS}):
                from_sql.apply_delta(r[0], r[1], r[2])
        if from_pq.yes != from_sql.yes or from_pq.no != from_sql.no:
            raise VerificationError(f"replay mismatch for {tk} in hour {hour_ms}")
