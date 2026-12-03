"""Database engine + batched async archiver (writes happen in a worker thread)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import defaultdict
from pathlib import Path

from sqlalchemy import create_engine, event, insert, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine

from . import schema as S

log = logging.getLogger("kqt.storage")


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA busy_timeout=30000")   # writers from several processes: wait, don't fail
            cur.close()
        return eng
    return create_engine(url, pool_pre_ping=True)


def init_db(engine: Engine) -> None:
    S.metadata.create_all(engine)
    with engine.begin() as c:
        if c.execute(select(S.schema_info.c.version)).first() is None:
            c.execute(insert(S.schema_info).values(version=S.SCHEMA_VERSION, applied_ts_ms=int(time.time() * 1000)))


def _upsert(engine: Engine, table, rows: list[dict], keys: list[str]):
    if engine.dialect.name == "sqlite":
        stmt = sqlite_insert(table)
        update_cols = {c.name: stmt.excluded[c.name] for c in table.columns if c.name not in keys}
        stmt = stmt.on_conflict_do_update(index_elements=keys, set_=update_cols)
    else:
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        stmt = pg_insert(table)
        update_cols = {c.name: stmt.excluded[c.name] for c in table.columns if c.name not in keys}
        stmt = stmt.on_conflict_do_update(index_elements=keys, set_=update_cols)
    return stmt, rows


def _insert_ignore(engine: Engine, table):
    if engine.dialect.name == "sqlite":
        return sqlite_insert(table).on_conflict_do_nothing()
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    return pg_insert(table).on_conflict_do_nothing()


UPSERT_KEYS = {
    "markets": ["ticker"], "paper_orders": ["client_order_id"], "paper_positions": ["ticker", "side"],
    "settlements": ["ticker"], "decisions": ["id"],
}
IGNORE_DUP = {"trades", "benchmark_ticks", "news", "config_versions"}


class Archiver:
    """Queue rows by table; flush in batches from a background task via a thread."""

    def __init__(self, engine: Engine, flush_interval_s: float = 1.0):
        self.engine = engine
        self.flush_interval_s = flush_interval_s
        self._buf: dict[str, list[dict]] = defaultdict(list)
        self._lock = asyncio.Lock()
        self.rows_written = 0
        self.last_flush_ts: float | None = None
        self.errors = 0
        self._tables = {t.name: t for t in S.metadata.sorted_tables}
        self.paused: set[str] = set()
        self.dropped: dict[str, int] = {}

    # Tables the storage guard may pause. Essential tables (paper_*, settlements, markets, notifications,
    # audit_log, config_versions, feed_events, benchmark_ticks, TRADE decisions) are never paused.
    PAUSABLE = frozenset({"book_deltas", "book_snapshots", "reference_ticks", "market_summaries", "trades",
                          "features", "strategy_outputs", "news"})

    def put(self, table: str, row: dict) -> None:
        if table in self.paused:
            self.dropped[table] = self.dropped.get(table, 0) + 1   # counted, reported in /api/storage
            return
        self._buf[table].append(row)

    def pause(self, tables: set[str]) -> None:
        self.paused = set(tables) & self.PAUSABLE

    def resume_all(self) -> None:
        self.paused = set()

    def _write(self, batches: dict[str, list[dict]]) -> int:
        n = 0
        with self.engine.begin() as c:
            for name, rows in batches.items():
                if not rows:
                    continue
                t = self._tables[name]
                if name in UPSERT_KEYS:
                    # de-duplicate within batch: last wins
                    keys = UPSERT_KEYS[name]
                    dedup = {tuple(r.get(k) for k in keys): r for r in rows}
                    for r in dedup.values():
                        stmt, _ = _upsert(self.engine, t, [r], keys)
                        c.execute(stmt, r)
                    n += len(dedup)
                elif name in IGNORE_DUP:
                    c.execute(_insert_ignore(self.engine, t), rows)
                    n += len(rows)
                else:
                    c.execute(insert(t), rows)
                    n += len(rows)
        return n

    async def flush(self) -> None:
        async with self._lock:
            batches, self._buf = self._buf, defaultdict(list)
            if not any(batches.values()):
                return
            try:
                self.rows_written += await asyncio.to_thread(self._write, batches)
                self.last_flush_ts = time.time()
            except Exception:  # noqa: BLE001
                self.errors += 1
                log.exception("archiver flush failed")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_interval_s)
            await self.flush()

    def record_config(self, data: dict) -> str:
        blob = json.dumps(data, sort_keys=True, default=str)
        h = hashlib.sha256(blob.encode()).hexdigest()
        self.put("config_versions", {"ts_ms": int(time.time() * 1000), "hash": h, "data": json.loads(blob)})
        return h


def integrity_report(engine: Engine) -> dict:
    """Dataset integrity checks: counts, seq gaps in archived deltas, benchmark gaps, orphan rows."""
    out: dict = {"tables": {}, "checks": []}
    with engine.connect() as c:
        for t in S.metadata.sorted_tables:
            out["tables"][t.name] = c.execute(text(f"SELECT COUNT(*) FROM {t.name}")).scalar()
        # benchmark gaps > 5s in last 6h, per index
        rows = c.execute(text(
            "SELECT index_id, source_ts_ms FROM benchmark_ticks WHERE source_ts_ms > :since ORDER BY index_id, source_ts_ms"),
            {"since": int(time.time() * 1000) - 6 * 3600 * 1000}).fetchall()
        gaps: dict[str, int] = defaultdict(int)
        prev: dict[str, int] = {}
        for idx, ts in rows:
            if idx in prev and ts - prev[idx] > 5000:
                gaps[idx] += 1
            prev[idx] = ts
        out["checks"].append({"name": "benchmark_gaps_gt_5s_last_6h", "result": dict(gaps)})
        orphan = c.execute(text(
            "SELECT COUNT(*) FROM paper_fills f LEFT JOIN paper_orders o ON f.client_order_id=o.client_order_id "
            "WHERE o.client_order_id IS NULL")).scalar()
        out["checks"].append({"name": "orphan_paper_fills", "result": orphan, "ok": orphan == 0})
        nonsim = c.execute(text("SELECT COUNT(*) FROM paper_orders WHERE simulated = 0")).scalar()
        out["checks"].append({"name": "paper_orders_all_simulated", "result": nonsim, "ok": nonsim == 0})
        dup_seq = c.execute(text(
            "SELECT COUNT(*) FROM (SELECT sid, seq, recv_ts_ms/3600000 h FROM book_deltas GROUP BY sid, seq, h HAVING COUNT(*)>1)")).scalar()
        out["checks"].append({"name": "duplicate_delta_seq_same_hour", "result": dup_seq})
    return out
