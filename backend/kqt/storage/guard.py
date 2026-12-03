"""Storage guard + retention manager.

Policy (all values configurable in .env, see Settings):
  * archive target 5 GB (warn), hard budget 6 GB (pause nonessential collection)
  * free-disk floor 15 GB (pause nonessential collection; never breached by our own writes or backfills)
  * warn margin: warn when free < floor + margin, or when the measured growth rate projects a breach within 24 h
  * hysteresis: resume only once free ≥ floor + margin/2 AND archive ≤ 95% of the hard budget

Essential data is NEVER paused: paper orders/fills/positions, settlements, TRADE decisions, markets, benchmark
ticks, notifications, audit log. Pausable: full-depth order books, reference ticks, summaries, trades,
strategy outputs, features, news.

Retention: nothing in the research archive is deleted without approval. Detailed order-book partitions older
than `detail_retention_hours` become *deletion candidates* only if a verified compact summary
(market_summaries) covers the same hour. They are deleted only when (a) the user approves a specific plan via
the API/dashboard, or (b) the user has opted in with KQT_RETENTION_AUTO_DELETE_DETAIL=true.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .rotation import HOUR_MS, SPEC_BY_TABLE

log = logging.getLogger("kqt.storage.guard")

NONESSENTIAL = {"book_deltas", "book_snapshots", "reference_ticks", "market_summaries", "trades",
                "strategy_outputs", "features", "news"}
# When paused we keep the cheapest high-value long-term record running if there is still room:
PAUSE_LEVEL_1 = NONESSENTIAL - {"market_summaries", "trades"}      # budget exceeded
PAUSE_LEVEL_2 = NONESSENTIAL                                        # free-disk floor reached
# Archiver-level pauses per collection level. L1/L2 also shrink what the service RECORDS (focus K, netting window,
# no depth deltas at L2) — see Terminal.apply_collection_level.
LEVEL_PAUSES: dict[int, set[str]] = {
    0: set(),
    1: set(),
    2: {"book_deltas", "reference_ticks", "features", "strategy_outputs", "news"},
    3: set(NONESSENTIAL),
}

SAMPLES_DDL = """CREATE TABLE IF NOT EXISTS storage_samples (
  ts_ms INTEGER PRIMARY KEY, sqlite_bytes INTEGER, parquet_bytes INTEGER, archive_bytes INTEGER,
  free_bytes INTEGER, state TEXT)"""
CONTROLS_DDL = """CREATE TABLE IF NOT EXISTS storage_controls (
  tbl TEXT PRIMARY KEY, reason TEXT, since_ts_ms INTEGER)"""
DROPS_DDL = """CREATE TABLE IF NOT EXISTS storage_drops (
  ts_ms INTEGER, tbl TEXT, rows INTEGER, reason TEXT, PRIMARY KEY (ts_ms, tbl))"""
PLANS_DDL = """CREATE TABLE IF NOT EXISTS retention_plans (
  plan_id TEXT PRIMARY KEY, created_ts_ms INTEGER, status TEXT, files TEXT, bytes INTEGER, reason TEXT,
  approved_ts_ms INTEGER, executed_ts_ms INTEGER)"""


@dataclass
class StoragePolicy:
    target_gb: float = 5.0
    hard_gb: float = 6.0
    min_free_gb: float = 15.0
    warn_margin_gb: float = 3.0
    detail_retention_hours: int = 72
    auto_delete_detail: bool = False


@dataclass
class StorageStatus:
    ts: float
    sqlite_bytes: int
    parquet_bytes: int
    archive_bytes: int
    free_bytes: int
    total_disk_bytes: int
    state: str                          # OK | WARN | PAUSED_BUDGET | PAUSED_DISK
    reasons: list[str] = field(default_factory=list)
    growth_bytes_per_day: float | None = None
    hours_to_hard_budget: float | None = None
    hours_to_free_floor: float | None = None
    paused_tables: list[str] = field(default_factory=list)
    backfill_allowed: bool = True
    level: int = 0                      # 0 FULL · 1 REDUCED · 2 MINIMAL · 3 SAFE_DEGRADED
    target_level: int = 0               # what the policy currently requires
    projection_basis: str = ""
    projection_rate: float | None = None


def dir_bytes(p: Path) -> int:
    if not p.exists():
        return 0
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class StorageGuard:
    def __init__(self, engine: Engine, data_dir: Path, parquet_root: Path, sqlite_path: Path | None,
                 policy: StoragePolicy, archiver=None, notifier=None, disk_usage=shutil.disk_usage):
        self.engine, self.data_dir, self.parquet_root = engine, Path(data_dir), Path(parquet_root)
        self.sqlite_path, self.policy, self.archiver, self.notifier = sqlite_path, policy, archiver, notifier
        self.disk_usage = disk_usage
        self.state = "OK"
        self.last: StorageStatus | None = None
        self.simulation: dict | None = None        # practical low-disk tests: {"free_bytes"|"archive_extra", "until"}
        self._dropped_seen: dict[str, int] = {}
        self._pause_reasons: dict[str, str] = {}
        self._headroom_since: int | None = None
        with engine.begin() as c:
            c.exec_driver_sql(SAMPLES_DDL)
            c.exec_driver_sql(PLANS_DDL)
            c.exec_driver_sql(CONTROLS_DDL)
            c.exec_driver_sql(DROPS_DDL)

    # ------------------------------------------------------------------ manual controls (persisted)
    def manual_pauses(self) -> dict[str, str]:
        with self.engine.connect() as c:
            return {r[0]: r[1] for r in c.execute(text("SELECT tbl, reason FROM storage_controls"))
                    if not r[0].startswith("__")}

    def set_manual_pause(self, tables: set[str], reason: str) -> None:
        with self.engine.begin() as c:
            for t in tables & NONESSENTIAL:
                c.execute(text("INSERT OR REPLACE INTO storage_controls VALUES (:t,:r,:now)"),
                          {"t": t, "r": reason, "now": int(time.time() * 1000)})

    def clear_manual_pause(self, tables: set[str] | None = None) -> None:
        """Clear manual table pauses. Internal controls (keys starting with '__', e.g. the persisted collection
        level) are never touched here."""
        targets = set(self.manual_pauses()) if tables is None else set(tables)
        with self.engine.begin() as c:
            for t in targets:
                if not t.startswith("__"):
                    c.execute(text("DELETE FROM storage_controls WHERE tbl=:t"), {"t": t})

    def simulate(self, free_gb: float | None = None, archive_gb: float | None = None, minutes: float = 5) -> None:
        """Practical test hook: pretend free disk / archive size for `minutes` (real data is never touched)."""
        self.simulation = {"free_bytes": None if free_gb is None else int(free_gb * 1e9),
                           "archive_bytes": None if archive_gb is None else int(archive_gb * 1e9),
                           "until": time.time() + minutes * 60}

    # ------------------------------------------------------------------ measurement
    def sqlite_bytes(self) -> int:
        if not self.sqlite_path:
            return 0
        return sum(os.path.getsize(p) for p in (self.sqlite_path, Path(f"{self.sqlite_path}-wal"),
                                                Path(f"{self.sqlite_path}-shm")) if os.path.exists(p))

    extra_paths: tuple[Path, ...] = ()       # other on-disk archives that count toward the budget

    def measure(self) -> tuple[int, int, int, int]:
        s, pq_b = self.sqlite_bytes(), dir_bytes(self.parquet_root)
        s += sum(dir_bytes(p) if p.is_dir() else (p.stat().st_size if p.exists() else 0) for p in self.extra_paths)
        du = self.disk_usage(self.data_dir)
        return s, pq_b, du.free, du.total

    def growth_per_day(self, window_h: float = 6.0) -> float | None:
        """Gross ingest rate in bytes/day: the sum of size INCREASES between consecutive samples over the window.
        Maintenance (rotation, vacuum) only ever shrinks the archive, so it is excluded instead of being netted
        against real growth (a plain regression across a vacuum reports large negative 'growth')."""
        since = int((time.time() - window_h * 3600) * 1000)
        with self.engine.connect() as c:
            # growth basis = main DB file + Parquet (the WAL oscillates with checkpoints and would be over-counted)
            pts = c.execute(text("SELECT ts_ms, sqlite_bytes + parquet_bytes FROM storage_samples WHERE ts_ms >= :s "
                                 "ORDER BY ts_ms"), {"s": since}).fetchall()
        if len(pts) < 3 or pts[-1][0] - pts[0][0] < 15 * 60_000:
            return None
        up = sum(max(0, b2 - b1) for (_, b1), (_, b2) in zip(pts, pts[1:]))
        return up / ((pts[-1][0] - pts[0][0]) / 86_400_000)

    def net_change_per_day(self, window_h: float = 6.0) -> float | None:
        since = int((time.time() - window_h * 3600) * 1000)
        with self.engine.connect() as c:
            pts = c.execute(text("SELECT ts_ms, archive_bytes FROM storage_samples WHERE ts_ms >= :s ORDER BY ts_ms"),
                            {"s": since}).fetchall()
        if len(pts) < 2 or pts[-1][0] == pts[0][0]:
            return None
        return (pts[-1][1] - pts[0][1]) / ((pts[-1][0] - pts[0][0]) / 86_400_000)

    # ------------------------------------------------------------------ policy
    # ------------------------------------------------------------------ collection-level ladder (persisted)
    def _get_control(self, key: str) -> dict | None:
        with self.engine.connect() as c:
            r = c.execute(text("SELECT reason FROM storage_controls WHERE tbl=:k"), {"k": key}).first()
        return None if r is None else json.loads(r[0])

    def _set_control(self, key: str, value: dict) -> None:
        with self.engine.begin() as c:
            c.execute(text("INSERT OR REPLACE INTO storage_controls VALUES (:k,:v,:t)"),
                      {"k": key, "v": json.dumps(value), "t": int(time.time() * 1000)})

    @property
    def level(self) -> int:
        """Effective level: the persisted level, or the stricter simulated level while a simulation runs."""
        lv = self._get_control("__collection_level__")
        persisted = 0 if lv is None else int(lv["level"])
        if self.simulation and time.time() < self.simulation["until"] and self.last is not None:
            return max(persisted, self.last.level)
        return persisted

    def level_info(self) -> dict:
        return self._get_control("__collection_level__") or {"level": 0, "reason": "default", "since_ts_ms": None,
                                                              "set_by": "default"}

    def _set_level(self, level: int, reason: str, set_by: str) -> None:
        self._set_control("__collection_level__", {"level": level, "reason": reason, "set_by": set_by,
                                                   "since_ts_ms": int(time.time() * 1000)})

    def restore_full_collection(self, reason: str = "user") -> dict:
        """The ONLY way back to L0 FULL (never automatic). Refused unless storage currently has headroom."""
        st = self.evaluate(record=False, allow_upgrade=False)
        if st.target_level > 0:
            raise PermissionError(f"refused: storage policy currently requires level ≥ {st.target_level} "
                                  f"({'; '.join(st.reasons)})")
        self._set_level(0, f"restored by user: {reason}", "user")
        return self.level_info()

    def target_level(self, archive: int, free: int, h_hard, h_free) -> tuple[int, list[str]]:
        P, gb = self.policy, 1e9
        why: list[str] = []
        lvl = 0
        if free < P.min_free_gb * gb:
            lvl, _ = 3, why.append(f"free disk {free / gb:.1f} GB < floor {P.min_free_gb} GB")
        if archive > P.hard_gb * gb:
            lvl, _ = 3, why.append(f"archive {archive / gb:.2f} GB > hard budget {P.hard_gb} GB")
        if lvl < 3 and self.level >= 2 and self._free_falling() and free < (P.min_free_gb + P.warn_margin_gb) * gb:
            lvl, _ = 3, why.append("free disk still falling at MINIMAL collection: safe degraded mode")
        if lvl < 2:
            if archive > P.target_gb * gb:
                lvl, _ = 2, why.append(f"archive {archive / gb:.2f} GB above target {P.target_gb} GB")
            if free < (P.min_free_gb + P.warn_margin_gb) * gb:
                lvl, _ = 2, why.append(f"free disk {free / gb:.1f} GB within {P.warn_margin_gb} GB of the floor")
            for name, h in (("hard budget", h_hard), ("free-disk floor", h_free)):
                if h is not None and h < 6:
                    lvl, _ = max(lvl, 2), why.append(f"projected to reach {name} in {h:.1f} h")
        if lvl < 1:
            for name, h in (("hard budget", h_hard), ("free-disk floor", h_free)):
                if h is not None and h < 24:
                    lvl, _ = 1, why.append(f"projected to reach {name} in {h:.1f} h")
        return lvl, why

    def _free_falling(self, minutes: int = 30, drop_bytes: float = 0.5e9) -> bool:
        since = int((time.time() - minutes * 60) * 1000)
        with self.engine.connect() as c:
            pts = c.execute(text("SELECT free_bytes FROM storage_samples WHERE ts_ms >= :s ORDER BY ts_ms"),
                            {"s": since}).fetchall()
        return len(pts) >= 3 and (pts[0][0] - pts[-1][0]) > drop_bytes

    def projection_rate(self) -> tuple[float | None, str]:
        """Bytes/day used for projections. Steady-state NET change once ≥2 h of samples (spans rotation +
        vacuum cycles); before that the conservative GROSS ingest (counts every increase, ignores shrink)."""
        since = int((time.time() - 6 * 3600) * 1000)
        with self.engine.connect() as c:
            pts = c.execute(text("SELECT ts_ms FROM storage_samples WHERE ts_ms >= :s ORDER BY ts_ms"),
                            {"s": since}).fetchall()
        if len(pts) >= 10 and pts[-1][0] - pts[0][0] >= 2 * 3_600_000:
            net = self.net_change_per_day()
            return (max(net or 0.0, 0.0), "net (≥2 h of samples incl. rotation)")
        return self.growth_per_day(), "gross ingest (conservative, <2 h of samples)"

    # ------------------------------------------------------------------ policy
    def evaluate(self, record: bool = True, allow_upgrade: bool = True) -> StorageStatus:
        P = self.policy
        gb = 1e9
        s, pq_b, free, total = self.measure()
        archive = s + pq_b
        simulated = False
        if self.simulation and time.time() < self.simulation["until"]:
            simulated = True
            if self.simulation["free_bytes"] is not None:
                free = self.simulation["free_bytes"]
            if self.simulation["archive_bytes"] is not None:
                archive = self.simulation["archive_bytes"]
        elif self.simulation:
            self.simulation = None
        growth = self.growth_per_day()
        rate, rate_basis = self.projection_rate()
        h_hard = h_free = None
        if rate and rate > 0:
            h_hard = max(0.0, (P.hard_gb * gb - archive) / rate * 24)
            h_free = max(0.0, (free - P.min_free_gb * gb) / rate * 24)
        tgt, reasons = self.target_level(archive, free, h_hard, h_free)
        cur = self.level
        now_ms = int(time.time() * 1000)
        if simulated:
            # test mode: apply the stricter level in memory only; never persist a simulated escalation
            new = max(cur, tgt)
        elif tgt > cur:                                  # escalate immediately
            self._set_level(tgt, "; ".join(reasons), "automatic")
            self._headroom_since = None
            new = tgt
        elif tgt < cur and allow_upgrade:
            # step down one level only after 30 min of continuous headroom; never automatically back to L0
            if self._headroom_since is None:
                self._headroom_since = now_ms
            floor_auto = 1
            if now_ms - self._headroom_since >= 30 * 60_000 and cur - 1 >= floor_auto:
                self._set_level(cur - 1, f"headroom verified for 30 min (target L{tgt})", "automatic")
                self._headroom_since = now_ms
            new = self.level
        else:
            if tgt >= cur:
                self._headroom_since = None
            new = cur
        state = {0: "OK", 1: "REDUCED", 2: "MINIMAL", 3: "SAFE_DEGRADED"}[new]
        if new == 0 and growth is not None and reasons:
            state = "WARN"
        if self.archiver is not None:
            self._log_drops()          # attribute drops to the reasons in force WHILE they were dropped
        auto = LEVEL_PAUSES[new]
        manual = self.manual_pauses()
        paused = set(auto) | set(manual)
        lvl_reason = "; ".join(reasons) if simulated else self.level_info().get("reason", "")
        self._pause_reasons = {t: (f"automatic L{new} {state}: {lvl_reason}" if t in auto else f"manual: {manual[t]}")
                               for t in paused}
        if new > 0 and not reasons:
            reasons.append(f"holding L{new} ({lvl_reason}); full collection is restored only by you")
        if manual:
            reasons.append("manual pause: " + ", ".join(f"{t} ({r})" for t, r in sorted(manual.items())))
        if simulated:
            reasons.append("SIMULATED storage values (test mode)")
        if self.archiver is not None:
            if paused:
                self.archiver.pause(paused)
            else:
                self.archiver.resume_all()
        st = StorageStatus(time.time(), s, pq_b, archive, free, total, state, reasons, growth, h_hard, h_free,
                           # user decision 2026-11-23: backfills allowed at L0 FULL or L1 REDUCED, never at L2/L3
                           sorted(paused), backfill_allowed=(new <= 1 and tgt <= 1 and not simulated),
                           level=new, target_level=tgt, projection_basis=rate_basis, projection_rate=rate)
        prev = self.state
        if state != prev:
            self._notify(prev, st)
        self.state, self.last = state, st
        if record and not simulated:
            with self.engine.begin() as c:
                main = os.path.getsize(self.sqlite_path) if self.sqlite_path and os.path.exists(self.sqlite_path) else s
                c.execute(text("INSERT OR REPLACE INTO storage_samples VALUES (:t,:s,:p,:a,:f,:st)"),
                          {"t": int(st.ts * 1000), "s": main, "p": pq_b, "a": archive, "f": free, "st": state})
        return st

    def _log_drops(self) -> None:
        """Persist how many observations each paused table did NOT record since the last check, and why."""
        now = int(time.time() * 1000)
        rows = []
        for t, n in dict(self.archiver.dropped).items():
            inc = n - self._dropped_seen.get(t, 0)
            if inc > 0:
                rows.append({"ts": now, "t": t, "n": inc, "r": self._pause_reasons.get(t, "paused")})
            self._dropped_seen[t] = n
        if rows:
            with self.engine.begin() as c:
                c.execute(text("INSERT OR REPLACE INTO storage_drops VALUES (:ts,:t,:n,:r)"), rows)

    def drop_log(self, limit: int = 100) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(text(
                "SELECT tbl, SUM(rows) rows, MIN(ts_ms) first_ts, MAX(ts_ms) last_ts, MAX(reason) reason "
                "FROM storage_drops GROUP BY tbl ORDER BY rows DESC LIMIT :l"), {"l": limit}).mappings()]

    def _notify(self, prev: str, st: StorageStatus) -> None:
        log.warning("storage state %s -> %s: %s", prev, st.state, "; ".join(st.reasons))
        if self.notifier is None:
            return
        import asyncio
        from ..notify.notifier import Notification
        sev = "critical" if st.state.startswith("PAUSED") else "warn" if st.state == "WARN" else "info"
        body = ("; ".join(st.reasons) or "storage back within policy") + \
               (f". Paused: {', '.join(st.paused_tables)}" if st.paused_tables else "")
        try:
            asyncio.get_running_loop()
            asyncio.ensure_future(self.notifier.send(Notification(
                "risk", f"Storage {st.state}", body, dedupe_key=f"storage:{st.state}:{int(st.ts) // 3600}",
                severity=sev), ttl_s=3600))
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ backfill gate
    def check_capacity(self, est_bytes: int, temp_bytes: int = 0) -> tuple[bool, str]:
        """Would writing `est_bytes` (plus transient `temp_bytes`) keep us inside every limit?"""
        P, gb = self.policy, 1e9
        s, pq_b, free, _ = self.measure()
        archive = s + pq_b
        if self.simulation and time.time() < self.simulation["until"]:
            free = self.simulation["free_bytes"] if self.simulation["free_bytes"] is not None else free
            archive = self.simulation["archive_bytes"] if self.simulation["archive_bytes"] is not None else archive
        archive_after = archive + est_bytes
        free_after = free - est_bytes - temp_bytes
        problems = []
        if archive_after > P.target_gb * gb:
            problems.append(f"archive would reach {archive_after / gb:.2f} GB (> target {P.target_gb} GB)")
        if free_after < (P.min_free_gb + P.warn_margin_gb) * gb:
            problems.append(f"free disk would fall to {free_after / gb:.1f} GB (< {P.min_free_gb + P.warn_margin_gb} GB)")
        if self.level > 1:
            problems.append(f"collection level is L{self.level} (backfills run only at L0 FULL or L1 REDUCED)")
        return (not problems), ("; ".join(problems) or "fits within policy")

    # ------------------------------------------------------------------ retention
    def _summary_covers(self, hour_ms: int) -> bool:
        with self.engine.connect() as c:
            n = c.execute(text("SELECT COALESCE(SUM(rows),0) FROM parquet_manifest WHERE tbl='market_summaries' "
                               "AND hour_start_ms=:h"), {"h": hour_ms}).scalar()
            if n:
                return True
            n = c.execute(text("SELECT COUNT(*) FROM market_summaries WHERE ts_ms>=:lo AND ts_ms<:hi"),
                          {"lo": hour_ms, "hi": hour_ms + HOUR_MS}).scalar()
        return bool(n)

    def deletion_candidates(self, now_ms: int | None = None) -> list[dict]:
        now_ms = now_ms or int(time.time() * 1000)
        cutoff = now_ms - self.policy.detail_retention_hours * HOUR_MS
        detail = [t for t, s in SPEC_BY_TABLE.items() if s.detail]
        with self.engine.connect() as c:
            rows = [dict(r) for r in c.execute(text(
                "SELECT tbl, hour_start_ms, part, path, bytes, rows FROM parquet_manifest "
                f"WHERE tbl IN ({','.join(repr(t) for t in detail)}) AND hour_start_ms + {HOUR_MS} <= :cut "
                "ORDER BY hour_start_ms"), {"cut": cutoff}).mappings()]
        return [dict(r, summary_verified=self._summary_covers(r["hour_start_ms"])) for r in rows]

    def create_plan(self, reason: str = "detail retention") -> dict | None:
        cands = [c for c in self.deletion_candidates() if c["summary_verified"]]
        if not cands:
            return None
        files = [c["path"] for c in cands]
        pid = hashlib.sha1(json.dumps(files).encode()).hexdigest()[:12]
        total = sum(c["bytes"] for c in cands)
        with self.engine.begin() as c:
            c.execute(text("INSERT OR IGNORE INTO retention_plans VALUES (:p,:t,'pending',:f,:b,:r,NULL,NULL)"),
                      {"p": pid, "t": int(time.time() * 1000), "f": json.dumps(files), "b": total, "r": reason})
        return self.get_plan(pid)

    def get_plan(self, pid: str) -> dict | None:
        with self.engine.connect() as c:
            r = c.execute(text("SELECT * FROM retention_plans WHERE plan_id=:p"), {"p": pid}).mappings().first()
        if r is None:
            return None
        d = dict(r)
        d["files"] = json.loads(d["files"])
        return d

    def list_plans(self) -> list[dict]:
        with self.engine.connect() as c:
            rows = [dict(r) for r in c.execute(text(
                "SELECT plan_id, created_ts_ms, status, bytes, reason, approved_ts_ms, executed_ts_ms, files "
                "FROM retention_plans ORDER BY created_ts_ms DESC LIMIT 50")).mappings()]
        for r in rows:
            r["n_files"] = len(json.loads(r.pop("files")))
        return rows

    def execute_plan(self, pid: str, approved_by_user: bool) -> dict:
        """Permanently delete the files of a plan. Requires explicit approval (or the user's standing opt-in)."""
        plan = self.get_plan(pid)
        if plan is None:
            raise KeyError(pid)
        if plan["status"] == "executed":
            return plan
        if not (approved_by_user or self.policy.auto_delete_detail):
            raise PermissionError("deleting research data requires explicit user approval")
        deleted, freed = 0, 0
        for rel in plan["files"]:
            p = self.parquet_root / rel
            # re-check at execution time: still past retention and still summary-covered
            parsed = __import__("kqt.storage.rotation", fromlist=["parse_part"]).parse_part(p)
            if parsed is None or not self._summary_covers(parsed[0]):
                continue
            if p.exists():
                freed += p.stat().st_size
                p.unlink()
                deleted += 1
            with self.engine.begin() as c:
                c.execute(text("DELETE FROM parquet_manifest WHERE path=:p"), {"p": rel})
        with self.engine.begin() as c:
            c.execute(text("UPDATE retention_plans SET status='executed', approved_ts_ms=:t, executed_ts_ms=:t "
                           "WHERE plan_id=:p"), {"t": int(time.time() * 1000), "p": pid})
            c.execute(text("INSERT INTO audit_log (ts_ms, kind, data) VALUES (:t, 'retention_delete', :d)"),
                      {"t": int(time.time() * 1000),
                       "d": json.dumps({"plan_id": pid, "files": deleted, "bytes": freed,
                                        "approved_by_user": approved_by_user,
                                        "auto_policy": self.policy.auto_delete_detail})})
        return dict(self.get_plan(pid), files_deleted=deleted, bytes_freed=freed)

    def to_public(self) -> dict:
        st = self.last
        return {"policy": asdict(self.policy), "status": None if st is None else asdict(st),
                "collection_level": self.level_info()}


class StorageBudgetExceeded(RuntimeError):
    pass


class GuardedJob:
    """Wrapper every backfill/download must use: estimate first, then re-check the guard before EVERY batch.
    The job stops (raises StorageBudgetExceeded) as soon as storage leaves OK or the next batch would not fit."""

    def __init__(self, guard: "StorageGuard", name: str, est_total_bytes: int, temp_bytes: int = 0):
        self.guard, self.name = guard, name
        ok, why = guard.check_capacity(est_total_bytes, temp_bytes)
        if not ok:
            raise StorageBudgetExceeded(f"{name}: refused before start — {why}")
        self.batches = 0

    def before_batch(self, est_batch_bytes: int) -> None:
        st = self.guard.evaluate(record=False)
        if st.level > 1 or st.target_level > 1 or st.state not in ("OK", "WARN", "REDUCED"):
            raise StorageBudgetExceeded(f"{self.name}: stopped after {self.batches} batches — storage {st.state}: "
                                        + "; ".join(st.reasons))
        ok, why = self.guard.check_capacity(est_batch_bytes)
        if not ok:
            raise StorageBudgetExceeded(f"{self.name}: stopped after {self.batches} batches — {why}")
        self.batches += 1


# Measured on this machine (2026-11-23): official CF 1 s ticks ≈ 3,600 rows per index-hour.
BACKFILL_BYTES_PER_UNIT = {
    "cf_index_hour": 30_000,          # ~3,600 whole-second ticks, ZSTD Parquet (refined after first real batch)
    "kalshi_market": 2_500,           # market metadata + result row
    "kalshi_candle_minute": 60,       # one 1-minute top-of-book candle row
}


def estimate_backfill(units: dict[str, int], measured: dict[str, float] | None = None) -> dict:
    per = dict(BACKFILL_BYTES_PER_UNIT, **(measured or {}))
    parts = {k: int(n * per[k]) for k, n in units.items()}
    total = sum(parts.values())
    return {"bytes": total, "gb": round(total / 1e9, 3), "parts": parts, "per_unit": per,
            "temp_bytes": int(total * 0.1)}
