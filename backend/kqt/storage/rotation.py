"""Hot/cold archive rotation: completed UTC hours of high-volume tables move from SQLite to Parquet (ZSTD).

Layout:   data/parquet/<table>/date=YYYY-MM-DD/hour=HH.pNN.parquet   (NN = part number, normally 00)

Exactly-once protocol (crash-safe; rotation can be interrupted at any point):
  1. Stream the hour's rows from SQLite in chunks → write `*.tmp` (never visible to readers).
  2. Verify the temp file: row count AND an order-independent key checksum must equal what was streamed.
     Book tables additionally pass a replay test: the book rebuilt from Parquet must equal the book rebuilt from
     SQLite for sampled tickers.
  3. fsync + atomic rename → record a manifest row (rows, bytes, sha256, key checksum).
  4. Delete from SQLite ONLY the keys read back from the verified Parquet file, in small batches.
Recovery: a part file present without a manifest row is verified and registered; a manifest row whose keys are
still in SQLite has those keys deleted. Rows are therefore never lost (deleted only after being verified on
disk) and never duplicated: readers ignore SQLite rows of a rotated hour (see store.py), and step 4 removes
exactly the keys in the file.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import text
from sqlalchemy.engine import Engine

log = logging.getLogger("kqt.rotation")

HOUR_MS = 3_600_000
_MASK = (1 << 64) - 1


@dataclass(frozen=True)
class RotationSpec:
    table: str
    ts_col: str
    keys: tuple[str, ...]
    hot_hours: int
    detail: bool = False          # detailed order-book data (subject to the detail retention policy)


# `keys` is a ROW IDENTITY, not just the integer id: SQLite reuses INTEGER PRIMARY KEY values once a table has been
# emptied (tables created without AUTOINCREMENT), so deletes must also match timestamp/ticker/sequence columns.
DEFAULT_SPECS: tuple[RotationSpec, ...] = (
    RotationSpec("book_deltas", "recv_ts_ms", ("id", "recv_ts_ms", "ticker", "seq", "clock"), 1, detail=True),
    RotationSpec("book_snapshots", "recv_ts_ms", ("id", "recv_ts_ms", "ticker", "source"), 2, detail=True),
    RotationSpec("trades", "recv_ts_ms", ("trade_id",), 6),
    RotationSpec("benchmark_ticks", "source_ts_ms", ("index_id", "source_ts_ms"), 6),
    RotationSpec("reference_ticks", "recv_ts_ms", ("id", "recv_ts_ms", "asset"), 6),
    RotationSpec("market_summaries", "ts_ms", ("id", "ts_ms", "ticker"), 6),
    RotationSpec("decisions", "ts_ms", ("id",), 6),
    RotationSpec("strategy_outputs", "ts_ms", ("id", "ts_ms", "ticker", "strategy"), 6),
)
SPEC_BY_TABLE = {s.table: s for s in DEFAULT_SPECS}

MANIFEST_DDL = """
CREATE TABLE IF NOT EXISTS parquet_manifest (
  tbl TEXT NOT NULL, hour_start_ms INTEGER NOT NULL, part INTEGER NOT NULL, path TEXT NOT NULL,
  rows INTEGER NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, key_sum TEXT NOT NULL,
  sqlite_bytes_est INTEGER, created_ts_ms INTEGER NOT NULL, PRIMARY KEY (tbl, hour_start_ms, part))
"""
SUPPORT_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_trades_recv_ts_ms ON trades (recv_ts_ms)",
    "CREATE INDEX IF NOT EXISTS ix_benchmark_ticks_source_ts_ms ON benchmark_ticks (source_ts_ms)",
    "CREATE INDEX IF NOT EXISTS ix_reference_ticks_recv_ts_ms ON reference_ticks (recv_ts_ms)",
)


class VerificationError(RuntimeError):
    pass


def part_path(root: Path, table: str, hour_ms: int, part: int) -> Path:
    t = time.gmtime(hour_ms / 1000)
    return root / table / f"date={time.strftime('%Y-%m-%d', t)}" / f"hour={t.tm_hour:02d}.p{part:02d}.parquet"


_PART_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})/hour=(\d{2})\.p(\d{2})\.parquet$")


def parse_part(path: Path) -> tuple[int, int] | None:
    m = _PART_RE.search(path.as_posix())
    if not m:
        return None
    import calendar
    hour_ms = calendar.timegm(time.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H")) * 1000
    return hour_ms, int(m.group(3))


def _key_hash(vals) -> int:
    h = hashlib.blake2b(repr(tuple(vals)).encode(), digest_size=8).digest()
    return int.from_bytes(h, "big")


class KeySum:
    """Order-independent checksum of a key multiset: (count, Σ hash mod 2^64, Σ hash² mod 2^64)."""

    def __init__(self):
        self.n, self.s1, self.s2 = 0, 0, 0

    def add(self, key_tuple) -> None:
        h = _key_hash(key_tuple)
        self.n += 1
        self.s1 = (self.s1 + h) & _MASK
        self.s2 = (self.s2 + h * h) & _MASK

    def value(self) -> str:
        return f"{self.n}:{self.s1:x}:{self.s2:x}"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_parquet_keys(path: Path, keys: tuple[str, ...]):
    """Stream key tuples from a Parquet file one row group at a time (never loads the whole file)."""
    pf = pq.ParquetFile(path)
    for i in range(pf.num_row_groups):
        tbl = pf.read_row_group(i, columns=list(keys))
        cols = [tbl.column(k).to_pylist() for k in keys]
        yield from zip(*cols)


def parquet_keysum(path: Path, keys: tuple[str, ...]) -> KeySum:
    ks = KeySum()
    for k in iter_parquet_keys(path, keys):
        ks.add(k)
    return ks


class Rotator:
    def __init__(self, engine: Engine, root: Path, specs: tuple[RotationSpec, ...] = DEFAULT_SPECS,
                 chunk_rows: int = 200_000, delete_batch: int = 20_000,
                 replay_check: Callable[[RotationSpec, int, Path], None] | None = None):
        self.engine, self.root, self.specs = engine, Path(root), specs
        self.chunk_rows, self.delete_batch = chunk_rows, delete_batch
        self.replay_check = replay_check
        self.stats = {"hours_rotated": 0, "rows_rotated": 0, "bytes_written": 0, "recovered_parts": 0,
                      "last_run_ts": None, "last_error": None, "verification_failures": 0}
        with engine.begin() as c:
            c.exec_driver_sql(MANIFEST_DDL)
            if engine.dialect.name == "sqlite":
                for ddl in SUPPORT_INDEXES:
                    c.exec_driver_sql(ddl)

    # ---------------------------------------------------------------- manifest helpers
    def manifest_parts(self, table: str, hour_ms: int) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(text(
                "SELECT * FROM parquet_manifest WHERE tbl=:t AND hour_start_ms=:h ORDER BY part"),
                {"t": table, "h": hour_ms}).mappings()]

    def rotated_hours(self, table: str) -> set[int]:
        with self.engine.connect() as c:
            return {r[0] for r in c.execute(text("SELECT DISTINCT hour_start_ms FROM parquet_manifest WHERE tbl=:t"),
                                            {"t": table})}

    # ---------------------------------------------------------------- planning
    def pending_hours(self, spec: RotationSpec, now_ms: int | None = None) -> list[int]:
        now_ms = now_ms or int(time.time() * 1000)
        cutoff = (now_ms // HOUR_MS - spec.hot_hours) * HOUR_MS
        with self.engine.connect() as c:
            lo = c.execute(text(f"SELECT MIN({spec.ts_col}) FROM {spec.table}")).scalar()
        if lo is None or lo >= cutoff:
            return []
        return list(range((lo // HOUR_MS) * HOUR_MS, cutoff, HOUR_MS))

    # ---------------------------------------------------------------- recovery
    def recover(self) -> int:
        """Register verified part files lacking a manifest row; finish interrupted deletes; drop stale temps."""
        n = 0
        for spec in self.specs:
            tdir = self.root / spec.table
            if not tdir.exists():
                continue
            for tmp in tdir.rglob("*.tmp"):
                tmp.unlink()                      # never-renamed temp: its rows are still in SQLite
            for f in tdir.rglob("*.parquet"):
                parsed = parse_part(f)
                if parsed is None:
                    continue
                hour_ms, part = parsed
                if not any(p["part"] == part for p in self.manifest_parts(spec.table, hour_ms)):
                    ks = parquet_keysum(f, spec.keys)
                    self._register(spec, hour_ms, part, f, ks, None)
                    n += 1
            for hour_ms in self.rotated_hours(spec.table):
                for p in self.manifest_parts(spec.table, hour_ms):
                    self._delete_keys(spec, self.root / p["path"])   # idempotent
        self.stats["recovered_parts"] += n
        return n

    def _register(self, spec, hour_ms, part, path: Path, ks: KeySum, sqlite_bytes_est: int | None):
        with self.engine.begin() as c:
            c.execute(text("INSERT OR REPLACE INTO parquet_manifest VALUES "
                           "(:t,:h,:part,:p,:r,:b,:s,:k,:est,:now)"),
                      {"t": spec.table, "h": hour_ms, "part": part, "p": str(path.relative_to(self.root)),
                       "r": ks.n, "b": path.stat().st_size, "s": _sha256(path), "k": ks.value(),
                       "est": sqlite_bytes_est, "now": int(time.time() * 1000)})

    # ---------------------------------------------------------------- one hour
    def rotate_hour(self, spec: RotationSpec, hour_ms: int) -> int:
        lo, hi = hour_ms, hour_ms + HOUR_MS
        existing = self.manifest_parts(spec.table, hour_ms)
        for p in existing:                                   # finish any interrupted delete first
            self._delete_keys(spec, self.root / p["path"])
        part = (max(p["part"] for p in existing) + 1) if existing else 0
        final = part_path(self.root, spec.table, hour_ms, part)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(final.name + ".tmp")
        writer, streamed, raw_bytes = None, KeySum(), 0
        try:
            with self.engine.connect() as c:
                res = c.execution_options(stream_results=True).execute(
                    text(f"SELECT * FROM {spec.table} WHERE {spec.ts_col} >= :lo AND {spec.ts_col} < :hi"),
                    {"lo": lo, "hi": hi})
                cols = list(res.keys())
                kidx = [cols.index(k) for k in spec.keys]
                while True:
                    batch = res.fetchmany(self.chunk_rows)
                    if not batch:
                        break
                    arrays = {}
                    for i, k in enumerate(cols):
                        v = [r[i] for r in batch]
                        if any(isinstance(x, (dict, list)) for x in v[:200]):
                            v = [None if x is None else json.dumps(x, default=str) for x in v]
                        arrays[k] = v
                    tbl = pa.table(arrays)
                    if writer is None:
                        writer = pq.ParquetWriter(tmp, tbl.schema, compression="zstd", compression_level=6)
                    else:
                        tbl = tbl.cast(writer.schema)
                    writer.write_table(tbl, row_group_size=self.chunk_rows)
                    for r in batch:
                        streamed.add(tuple(r[i] for i in kidx))
                        raw_bytes += sum(len(str(x)) for x in r) if streamed.n % 97 == 0 else 0
            if writer is None:
                return 0
            writer.close()
            writer = None
            with open(tmp, "rb+") as f:
                os.fsync(f.fileno())
            # ---- verification (nothing has been deleted yet) ----
            meta_rows = pq.ParquetFile(tmp).metadata.num_rows
            file_ks = parquet_keysum(tmp, spec.keys)
            if meta_rows != streamed.n or file_ks.value() != streamed.value():
                self.stats["verification_failures"] += 1
                raise VerificationError(f"{spec.table} {hour_ms}: rows {meta_rows}/{streamed.n}, "
                                        f"keys {file_ks.value()} != {streamed.value()}")
            if self.replay_check is not None:
                self.replay_check(spec, hour_ms, tmp)    # raises VerificationError on mismatch
            os.replace(tmp, final)
            self._register(spec, hour_ms, part, final, streamed, raw_bytes * 97)
            self._delete_keys(spec, final)
            self.stats["hours_rotated"] += 1
            self.stats["rows_rotated"] += streamed.n
            self.stats["bytes_written"] += final.stat().st_size
            return streamed.n
        finally:
            if writer is not None:
                writer.close()
            if tmp.exists():
                tmp.unlink()

    def _delete_keys(self, spec: RotationSpec, path: Path) -> int:
        """Delete from SQLite exactly the keys contained in a verified Parquet file (batched)."""
        if not path.exists():
            return 0
        deleted, buf = 0, []
        cond = " AND ".join(f"{k} IS :{k}" for k in spec.keys)     # IS = null-safe equality in SQLite
        for key in iter_parquet_keys(path, spec.keys):
            buf.append(dict(zip(spec.keys, key)))
            if len(buf) >= self.delete_batch:
                deleted += self._delete_batch(spec, cond, buf)
                buf = []
        if buf:
            deleted += self._delete_batch(spec, cond, buf)
        return deleted

    def _delete_batch(self, spec, cond, rows) -> int:
        with self.engine.begin() as c:
            res = c.execute(text(f"DELETE FROM {spec.table} WHERE {cond}"), rows)
            n = res.rowcount if res.rowcount and res.rowcount > 0 else 0
        time.sleep(0.005)          # yield to the live archiver between batches
        return n

    def vacuum_step(self, pages: int = 25_000) -> dict:
        """Return freed pages to the OS (needs auto_vacuum=INCREMENTAL) and truncate the WAL. Uses the raw DBAPI
        cursor because the pragma frees pages only as its result rows are stepped."""
        raw = self.engine.raw_connection()
        try:
            cur = raw.cursor()
            mode = cur.execute("PRAGMA auto_vacuum").fetchone()[0]
            free_before = cur.execute("PRAGMA freelist_count").fetchone()[0]
            if mode == 2:
                cur.execute(f"PRAGMA incremental_vacuum({int(pages)})").fetchall()
            raw.commit()
            cur.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            free_after = cur.execute("PRAGMA freelist_count").fetchone()[0]
            return {"auto_vacuum": mode, "freelist_before": free_before, "freelist_after": free_after}
        finally:
            raw.close()

    # ---------------------------------------------------------------- full pass
    def run_once(self, max_hours: int = 6, vacuum_pages: int = 25_000) -> dict:
        """One rotation pass. A process-wide file lock guarantees a single rotator at a time."""
        import fcntl
        self.root.mkdir(parents=True, exist_ok=True)
        lock = open(self.root / ".rotation.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return dict(self.stats, hours_this_pass=0, skipped="another rotator holds the lock")
        try:
            return self._run_locked(max_hours, vacuum_pages)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def _run_locked(self, max_hours: int, vacuum_pages: int) -> dict:
        done = 0
        try:
            for spec in self.specs:
                for h in self.pending_hours(spec):
                    if done >= max_hours:
                        break
                    self.rotate_hour(spec, h)
                    done += 1
            if self.engine.dialect.name == "sqlite":
                self.vacuum_step(vacuum_pages)
            self.stats["last_error"] = None
        except Exception as e:  # noqa: BLE001
            self.stats["last_error"] = repr(e)[:300]
            log.exception("rotation failed")
        self.stats["last_run_ts"] = time.time()
        return dict(self.stats, hours_this_pass=done)
