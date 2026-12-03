"""Unified, streaming access to archived data across the hot SQLite store and cold Parquet partitions.

Never loads whole tables: Parquet is read one record batch at a time, SQLite with fetchmany(). For every hour
that has a manifest entry the Parquet files are authoritative and any SQLite rows still present for that hour
(e.g. between rename and delete during a rotation) are ignored, so readers never see duplicates.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterator

import pyarrow.parquet as pq
from sqlalchemy import text
from sqlalchemy.engine import Engine

from .rotation import HOUR_MS, SPEC_BY_TABLE

Row = dict


class ArchiveStore:
    def __init__(self, engine: Engine, root: Path):
        self.engine, self.root = engine, Path(root)

    def _parts(self, table: str, t0: int, t1: int) -> list[tuple[int, Path]]:
        with self.engine.connect() as c:
            try:
                rows = c.execute(text(
                    "SELECT hour_start_ms, path FROM parquet_manifest WHERE tbl=:t AND hour_start_ms >= :lo "
                    "AND hour_start_ms < :hi ORDER BY hour_start_ms, part"),
                    {"t": table, "lo": (t0 // HOUR_MS) * HOUR_MS, "hi": t1}).fetchall()
            except Exception:  # noqa: BLE001 — manifest not created yet
                rows = []
        return [(h, self.root / p) for h, p in rows]

    def iter_rows(self, table: str, t0: int, t1: int, where: Callable[[Row], bool] | None = None,
                  columns: list[str] | None = None, sql_filter: str = "", params: dict | None = None,
                  batch: int = 50_000) -> Iterator[Row]:
        """Yield rows with t0 <= ts < t1 from Parquet (rotated hours) then SQLite (other hours)."""
        spec = SPEC_BY_TABLE.get(table)
        ts_col = spec.ts_col if spec else "ts_ms"
        parts = self._parts(table, t0, t1)
        rotated = {h for h, _ in parts}
        for _, path in parts:
            if not path.exists():
                continue
            pf = pq.ParquetFile(path)
            for rb in pf.iter_batches(batch_size=batch, columns=columns):
                for r in rb.to_pylist():
                    ts = r.get(ts_col)
                    if ts is not None and t0 <= ts < t1 and (where is None or where(r)):
                        yield r
        cols = ", ".join(columns) if columns else "*"
        q = f"SELECT {cols} FROM {table} WHERE {ts_col} >= :t0 AND {ts_col} < :t1 {sql_filter}"
        with self.engine.connect() as c:
            res = c.execution_options(stream_results=True).execute(text(q), {"t0": t0, "t1": t1, **(params or {})})
            keys = list(res.keys())
            while True:
                chunk = res.fetchmany(batch)
                if not chunk:
                    break
                for r in chunk:
                    d = dict(zip(keys, r))
                    ts = d.get(ts_col)
                    if ts is not None and (ts // HOUR_MS) * HOUR_MS in rotated:
                        continue          # hour already authoritative in Parquet
                    if where is None or where(d):
                        yield d
