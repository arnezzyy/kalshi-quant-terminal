import os
import shutil
from collections import namedtuple
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from sqlalchemy import text

from kqt.storage import rotation as R
from kqt.storage.db import Archiver, init_db, make_engine
from kqt.storage.guard import StorageGuard, StoragePolicy, estimate_backfill
from kqt.storage.replay import book_at, replay_equal_check
from kqt.storage.store import ArchiveStore

H = R.HOUR_MS
T0 = 1_795_000_000_000 // H * H          # an hour boundary


def mk(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path}/a.db")
    init_db(eng)
    return eng


def fill_deltas(eng, hour=T0, n=500, tickers=("A", "B", "C"), start_id=None):
    rows = []
    for i in range(n):
        rows.append({"ticker": tickers[i % len(tickers)], "sid": 1, "seq": i + 1, "clock": i + 1,
                     "side": "yes" if i % 2 else "no", "price": f"0.{10 + i % 50:02d}", "delta": "5" if i % 3 else "-2",
                     "exch_ts_ms": hour + i * 1000, "recv_ts_ms": hour + i * 1000})
    with eng.begin() as c:
        c.execute(text("INSERT INTO book_deltas (ticker,sid,seq,clock,side,price,delta,exch_ts_ms,recv_ts_ms) VALUES "
                       "(:ticker,:sid,:seq,:clock,:side,:price,:delta,:exch_ts_ms,:recv_ts_ms)"), rows)
    return rows


def count(eng, table, lo=T0, hi=T0 + H):
    ts = R.SPEC_BY_TABLE[table].ts_col
    with eng.connect() as c:
        return c.execute(text(f"SELECT COUNT(*) FROM {table} WHERE {ts}>=:lo AND {ts}<:hi"), {"lo": lo, "hi": hi}).scalar()


def deltas_spec():
    return R.SPEC_BY_TABLE["book_deltas"]


# ---------------------------------------------------------------- rotation: exactly once
def test_rotation_moves_hour_exactly_once(tmp_path):
    eng = mk(tmp_path)
    fill_deltas(eng)
    rot = R.Rotator(eng, tmp_path / "pq", replay_check=lambda s, h, p: replay_equal_check(eng, tmp_path / "pq", s.table, h, p))
    assert rot.rotate_hour(deltas_spec(), T0) == 500
    assert count(eng, "book_deltas") == 0
    parts = rot.manifest_parts("book_deltas", T0)
    assert len(parts) == 1 and parts[0]["rows"] == 500
    f = tmp_path / "pq" / parts[0]["path"]
    assert pq.ParquetFile(f).metadata.num_rows == 500
    assert parts[0]["sha256"] == R._sha256(f)
    rows = list(ArchiveStore(eng, tmp_path / "pq").iter_rows("book_deltas", T0, T0 + H))
    assert len(rows) == 500 and len({r["id"] for r in rows}) == 500


def test_crash_after_rename_before_delete_no_duplicates_no_loss(tmp_path, monkeypatch):
    eng = mk(tmp_path)
    fill_deltas(eng)
    rot = R.Rotator(eng, tmp_path / "pq")
    calls = {"n": 0}
    orig = R.Rotator._delete_keys

    def crash(self, spec, path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated crash during delete")
        return orig(self, spec, path)
    monkeypatch.setattr(R.Rotator, "_delete_keys", crash)
    with pytest.raises(RuntimeError):
        rot.rotate_hour(deltas_spec(), T0)
    # rows exist in BOTH stores now — readers must still see each row exactly once
    assert count(eng, "book_deltas") == 500
    rows = list(ArchiveStore(eng, tmp_path / "pq").iter_rows("book_deltas", T0, T0 + H))
    assert len(rows) == 500
    rot2 = R.Rotator(eng, tmp_path / "pq")
    rot2.recover()
    assert count(eng, "book_deltas") == 0
    assert len(rot2.manifest_parts("book_deltas", T0)) == 1          # no duplicate part written
    assert len(list(ArchiveStore(eng, tmp_path / "pq").iter_rows("book_deltas", T0, T0 + H))) == 500


def test_crash_before_rename_leaves_sqlite_intact(tmp_path, monkeypatch):
    eng = mk(tmp_path)
    fill_deltas(eng)
    rot = R.Rotator(eng, tmp_path / "pq")
    monkeypatch.setattr(R.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        rot.rotate_hour(deltas_spec(), T0)
    assert count(eng, "book_deltas") == 500                         # nothing deleted
    assert not list((tmp_path / "pq").rglob("*.parquet"))           # nothing published
    assert not list((tmp_path / "pq").rglob("*.tmp"))               # temp cleaned up
    monkeypatch.undo()
    assert R.Rotator(eng, tmp_path / "pq").rotate_hour(deltas_spec(), T0) == 500


def test_unregistered_part_file_is_recovered(tmp_path, monkeypatch):
    eng = mk(tmp_path)
    fill_deltas(eng)
    rot = R.Rotator(eng, tmp_path / "pq")
    monkeypatch.setattr(R.Rotator, "_register", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        rot.rotate_hour(deltas_spec(), T0)
    monkeypatch.undo()
    assert count(eng, "book_deltas") == 500
    rot2 = R.Rotator(eng, tmp_path / "pq")
    assert rot2.recover() == 1
    assert count(eng, "book_deltas") == 0
    assert rot2.manifest_parts("book_deltas", T0)[0]["rows"] == 500


def test_verification_failure_deletes_nothing(tmp_path, monkeypatch):
    eng = mk(tmp_path)
    fill_deltas(eng)
    rot = R.Rotator(eng, tmp_path / "pq")
    bad = R.KeySum()
    bad.add(("x",))
    monkeypatch.setattr(R, "parquet_keysum", lambda path, keys: bad)
    with pytest.raises(R.VerificationError):
        rot.rotate_hour(deltas_spec(), T0)
    assert count(eng, "book_deltas") == 500
    assert not list((tmp_path / "pq").rglob("*.parquet"))
    assert rot.stats["verification_failures"] == 1


def test_replay_check_detects_divergence(tmp_path, monkeypatch):
    eng = mk(tmp_path)
    fill_deltas(eng)

    def tamper(spec, hour, tmp):
        with eng.begin() as c:   # make SQLite disagree with the file just written
            c.execute(text("UPDATE book_deltas SET delta='999' WHERE id=(SELECT MIN(id) FROM book_deltas WHERE ticker='A')"))
        replay_equal_check(eng, tmp_path / "pq", spec.table, hour, tmp)
    rot = R.Rotator(eng, tmp_path / "pq", replay_check=tamper)
    with pytest.raises(R.VerificationError, match="replay mismatch"):
        rot.rotate_hour(deltas_spec(), T0)
    assert count(eng, "book_deltas") == 500


def test_late_rows_go_to_a_new_part(tmp_path):
    eng = mk(tmp_path)
    fill_deltas(eng, n=100)
    rot = R.Rotator(eng, tmp_path / "pq")
    rot.rotate_hour(deltas_spec(), T0)
    fill_deltas(eng, n=30)                      # rows for an already-rotated hour arrive later
    assert rot.rotate_hour(deltas_spec(), T0) == 30
    parts = rot.manifest_parts("book_deltas", T0)
    assert [p["part"] for p in parts] == [0, 1]
    assert len(list(ArchiveStore(eng, tmp_path / "pq").iter_rows("book_deltas", T0, T0 + H))) == 130


def test_book_replay_across_parquet_and_sqlite_and_focus_exit(tmp_path):
    eng = mk(tmp_path)
    with eng.begin() as c:
        c.execute(text("INSERT INTO book_snapshots (ticker,source,sid,seq,clock,yes,no,recv_ts_ms) VALUES "
                       "('A','focus_enter',1,NULL,10,'[[\"0.40\",\"100\"]]','[[\"0.58\",\"50\"]]',:t)"), {"t": T0 + 1000})
        c.execute(text("INSERT INTO book_deltas (ticker,sid,seq,clock,side,price,delta,exch_ts_ms,recv_ts_ms) VALUES "
                       "('A',1,5,11,'yes','0.41','20',:t,:t)"), {"t": T0 + 2000})
        c.execute(text("INSERT INTO book_deltas (ticker,sid,seq,clock,side,price,delta,exch_ts_ms,recv_ts_ms) VALUES "
                       "('A',1,6,12,'no','0.58','-50',:t,:t)"), {"t": T0 + H + 5000})     # next hour (stays in SQLite)
    rot = R.Rotator(eng, tmp_path / "pq")
    rot.rotate_hour(R.SPEC_BY_TABLE["book_snapshots"], T0)
    rot.rotate_hour(deltas_spec(), T0)
    b, info = book_at(eng, "A", T0 + 3000, root=tmp_path / "pq")
    assert info["complete"] and str(b.best_yes_bid()) == "0.41"
    b2, _ = book_at(eng, "A", T0 + H + 6000, root=tmp_path / "pq")
    assert b2.best_yes_ask() is None                     # NO side emptied by the SQLite-resident delta
    with eng.begin() as c:
        c.execute(text("INSERT INTO book_snapshots (ticker,source,sid,seq,clock,yes,no,recv_ts_ms) VALUES "
                       "('A','focus_exit',1,NULL,12,'[]','[]',:t)"), {"t": T0 + H + 7000})
    b3, info3 = book_at(eng, "A", T0 + H + 8000, root=tmp_path / "pq")
    assert b3 is None and "outside focus" in info3["reason"]


# ---------------------------------------------------------------- guard
DU = namedtuple("DU", "total used free")


class FakeGuard(StorageGuard):
    def __init__(self, *a, sqlite=0, parquet=0, free=100e9, **k):
        self._fake = [sqlite, parquet, free]
        super().__init__(*a, **k)

    def measure(self):
        return int(self._fake[0]), int(self._fake[1]), int(self._fake[2]), int(500e9)


def test_backfill_gate_and_estimate(tmp_path):
    eng = mk(tmp_path)
    g = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), sqlite=1e9, free=40e9)
    g.evaluate()
    est = estimate_backfill({"cf_index_hour": 5 * 24 * 30})          # 30 days x 5 indices
    assert est["bytes"] == 5 * 24 * 30 * 30_000
    ok, why = g.check_capacity(est["bytes"], est["temp_bytes"])
    assert ok, why
    ok, why = g.check_capacity(int(5e9))
    assert not ok and "target" in why


# ---------------------------------------------------------------- retention
def test_retention_requires_approval_and_summary(tmp_path):
    eng = mk(tmp_path)
    old = T0 - 200 * H
    fill_deltas(eng, hour=old, n=50)
    rot = R.Rotator(eng, tmp_path / "pq")
    rot.rotate_hour(deltas_spec(), old)
    g = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(detail_retention_hours=72))
    cands = g.deletion_candidates(now_ms=T0)
    assert len(cands) == 1 and cands[0]["summary_verified"] is False
    assert g.create_plan() is None                            # no compact summary → never a deletion candidate
    with eng.begin() as c:
        c.execute(text("INSERT INTO market_summaries (ts_ms,ticker,yes_bid,yes_ask) VALUES (:t,'A','0.4','0.42')"),
                  {"t": old + 1000})
    plan = g.create_plan()
    assert plan and plan["status"] == "pending" and len(plan["files"]) == 1
    with pytest.raises(PermissionError):
        g.execute_plan(plan["plan_id"], approved_by_user=False)
    f = tmp_path / "pq" / plan["files"][0]
    assert f.exists()
    res = g.execute_plan(plan["plan_id"], approved_by_user=True)
    assert res["files_deleted"] == 1 and not f.exists()
    with eng.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM audit_log WHERE kind='retention_delete'")).scalar() == 1


# ---------------------------------------------------------------- SQLite actually releases space
@pytest.mark.parametrize("mode,expect_shrink", [("INCREMENTAL", True), ("NONE", False)])
def test_sqlite_space_release_requires_incremental_vacuum(tmp_path, mode, expect_shrink):
    import sqlite3
    p = tmp_path / f"v_{mode}.db"
    c = sqlite3.connect(p)
    c.execute(f"PRAGMA auto_vacuum={mode}")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, blob TEXT)")
    c.executemany("INSERT INTO t (blob) VALUES (?)", [("x" * 500,) for _ in range(20000)])
    c.commit()
    before = os.path.getsize(p)
    c.execute("DELETE FROM t WHERE id % 10 != 0")
    c.commit()
    c.execute("PRAGMA incremental_vacuum").fetchall()   # must be stepped to free pages
    c.commit()
    after = os.path.getsize(p)
    c.close()
    if expect_shrink:
        assert after < before * 0.25
    else:
        assert after == before          # space is only reused internally, never returned to the OS


def test_single_rotator_lock(tmp_path):
    import fcntl
    eng = mk(tmp_path)
    (tmp_path / "pq").mkdir()
    held = open(tmp_path / "pq" / ".rotation.lock", "w")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    res = R.Rotator(eng, tmp_path / "pq").run_once()
    assert res["hours_this_pass"] == 0 and "lock" in res["skipped"]
    fcntl.flock(held, fcntl.LOCK_UN)
    held.close()


def test_delta_netting_preserves_book_at_window_boundaries():
    import random
    from kqt.marketdata.orderbook import OrderBook
    from kqt.storage.netting import DeltaNetter
    rng = random.Random(7)
    live, replay = OrderBook("A"), OrderBook("A")
    live.apply_snapshot([["0.40", "100"]], [["0.58", "100"]])
    replay.apply_snapshot([["0.40", "100"]], [["0.58", "100"]])
    net = DeltaNetter(1000)
    archived = []
    t = 0
    for i in range(5000):
        t += rng.randint(1, 40)                         # ~20 ms between deltas
        side = rng.choice(["yes", "no"])
        price = f"0.{rng.randint(35, 60):02d}"
        cur = (live.yes if side == "yes" else live.no).get(__import__("decimal").Decimal(price), 0)
        d = rng.choice([5, 10, -5]) if cur >= 5 else rng.choice([5, 10])
        live.apply_delta(side, price, str(d))
        archived += net.add("A", 1, i, i, side, price, str(d), t, t)
        if i % 997 == 0 and i:                          # exchange snapshot mid-window supersedes pending
            net.discard("A")
            snap_yes = [[str(p), str(q)] for p, q in live.yes.items()]
            snap_no = [[str(p), str(q)] for p, q in live.no.items()]
            archived.append({"snapshot": (snap_yes, snap_no)})
    archived += net.flush()
    for row in archived:
        if "snapshot" in row:
            replay.apply_snapshot(*row["snapshot"])
        else:
            replay.apply_delta(row["side"], row["price"], row["delta"])
    assert replay.yes == live.yes and replay.no == live.no
    st = net.stats()
    assert st["rows_out"] < st["raw_in"]                 # netting actually reduced volume


def test_delta_netting_disabled_passes_through():
    from kqt.storage.netting import DeltaNetter
    n = DeltaNetter(0)
    rows = n.add("A", 1, 1, 1, "yes", "0.40", "5", 1, 1)
    assert len(rows) == 1 and rows[0]["delta"] == "5"


def test_manual_pause_persists_and_drops_are_logged_with_reason(tmp_path):
    eng = mk(tmp_path)
    arch = Archiver(eng)
    g = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), archiver=arch, sqlite=1e9, free=100e9)
    g.set_manual_pause({"book_deltas", "paper_orders"}, "verifying safeguards")   # essential table ignored
    st = g.evaluate()
    assert st.paused_tables == ["book_deltas"] and any("manual pause" in r for r in st.reasons)
    for _ in range(7):
        arch.put("book_deltas", {"ticker": "A"})
    g.evaluate()
    log = g.drop_log()
    assert log[0]["tbl"] == "book_deltas" and log[0]["rows"] == 7 and "verifying safeguards" in log[0]["reason"]
    g2 = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), archiver=arch, sqlite=1e9, free=100e9)
    assert "book_deltas" in g2.manual_pauses()                                    # survives restart
    g2.clear_manual_pause()
    assert g2.evaluate().paused_tables == []


def test_backfill_refused_if_it_would_breach_floor_including_temp_space(tmp_path):
    from kqt.storage.guard import GuardedJob, StorageBudgetExceeded
    eng = mk(tmp_path)
    g = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), sqlite=1e9, free=19e9)
    g.evaluate()
    with pytest.raises(StorageBudgetExceeded):   # 0.5 GB data + 0.6 GB temp would leave < 18 GB
        GuardedJob(g, "big", est_total_bytes=int(0.5e9), temp_bytes=int(0.6e9))


def test_growth_ignores_maintenance_shrink(tmp_path):
    eng = mk(tmp_path)
    g = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), sqlite=1e9, free=100e9)
    import time as _t
    now = int(_t.time() * 1000)
    # +0.1 GB every 20 min, with a 1.4 GB vacuum drop in the middle
    sizes = [2.0e9, 2.1e9, 2.2e9, 0.8e9, 0.9e9, 1.0e9]
    with eng.begin() as c:
        for i, a in enumerate(sizes):
            c.execute(text("INSERT INTO storage_samples VALUES (:t,:a,0,:a,:f,'OK')"),
                      {"t": now - (len(sizes) - 1 - i) * 1_200_000, "a": int(a), "f": int(100e9)})
    gross = g.growth_per_day()
    assert gross == pytest.approx(0.4e9 / (100 / 1440), rel=0.01)    # 0.4 GB of real ingest over 100 min
    assert g.net_change_per_day() < 0


def _guard(tmp_path, **kw):
    eng = mk(tmp_path)
    arch = Archiver(eng)
    return eng, arch, FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), archiver=arch, **kw)


def test_ladder_escalates_immediately_and_never_auto_restores_full(tmp_path, monkeypatch):
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=100e9)
    st = g.evaluate(record=False)
    assert st.level == 0 and st.state == "OK" and st.backfill_allowed
    g._fake = [5.5e9, 0, 100e9]                         # over 5 GB target → MINIMAL
    st = g.evaluate(record=False)
    assert st.level == 2 and st.state == "MINIMAL" and "book_deltas" in arch.paused and not st.backfill_allowed
    assert "market_summaries" not in arch.paused and "trades" not in arch.paused
    g._fake = [6.5e9, 0, 100e9]                         # over hard budget → SAFE_DEGRADED
    st = g.evaluate(record=False)
    assert st.level == 3 and st.state == "SAFE_DEGRADED" and "market_summaries" in arch.paused
    arch.put("paper_orders", {"client_order_id": "x"})  # essential records are never dropped
    arch.put("book_deltas", {"ticker": "A"})
    assert "paper_orders" not in arch.dropped and arch.dropped["book_deltas"] == 1
    g._fake = [1e9, 0, 100e9]                           # headroom returns
    assert g.evaluate(record=False).level == 3                      # no immediate step-down
    import kqt.storage.guard as G
    clock = [__import__("time").time()]
    monkeypatch.setattr(G.time, "time", lambda: clock[0])
    for expect in (2, 1, 1, 1):                         # one level per 30 min of headroom, floor at L1
        clock[0] += 31 * 60
        g.evaluate(record=False)
        g.evaluate(record=False)
        assert g.level == expect
    assert g.last.backfill_allowed                      # user policy: backfills allowed at L0 or L1
    info = g.restore_full_collection("tested")          # only the user restores L0
    assert info["level"] == 0 and info["set_by"] == "user" and g.evaluate(record=False).backfill_allowed


def test_level_persists_across_restart_and_applies_before_writes(tmp_path):
    eng, arch, g = _guard(tmp_path, sqlite=6.5e9, free=100e9)
    assert g.evaluate().level == 3
    arch2 = Archiver(eng)                               # "restart": new process objects, same database
    g2 = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), archiver=arch2, sqlite=1e9, free=100e9)
    assert g2.level == 3
    st = g2.evaluate()                                  # healthy disk, but the persisted level holds
    assert st.level == 3 and "book_deltas" in arch2.paused
    with pytest.raises(PermissionError):                # cannot restore while policy still requires protection
        g3 = FakeGuard(eng, tmp_path, tmp_path / "pq", None, StoragePolicy(), sqlite=5.5e9, free=100e9)
        g3.restore_full_collection("too early")


def test_projection_triggers_reduction_before_any_breach(tmp_path):
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=100e9)
    import time as _t
    now = int(_t.time() * 1000)
    with eng.begin() as c:   # 1 GB/hour of real growth for 3 hours (net, spans ≥2 h)
        for i in range(13):
            c.execute(text("INSERT INTO storage_samples VALUES (:t,:a,0,:a,:f,'OK')"),
                      {"t": now - (12 - i) * 900_000, "a": int(1e9 + i * 0.25e9), "f": int(100e9)})
    st = g.evaluate()
    assert "net" in st.projection_basis and st.projection_rate == pytest.approx(24e9, rel=0.05)
    assert st.hours_to_hard_budget == pytest.approx(5.0, rel=0.1)
    assert st.level == 2 and any("projected" in r for r in st.reasons)   # <6 h → MINIMAL, nothing breached yet
    assert not st.backfill_allowed


def test_simulated_low_disk_stops_collection_and_backfill_before_floor(tmp_path):
    from kqt.storage.guard import GuardedJob, StorageBudgetExceeded
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=40e9)
    g.evaluate()
    job = GuardedJob(g, "cf backfill", est_total_bytes=int(0.5e9))
    job.before_batch(int(10e6))
    job.before_batch(int(10e6))
    g.simulate(free_gb=17.5)            # within 3 GB of the floor → MINIMAL → backfill must stop
    with pytest.raises(StorageBudgetExceeded, match="stopped after 2 batches"):
        job.before_batch(int(10e6))
    g.simulate(free_gb=14.9)            # below the floor → SAFE_DEGRADED
    st = g.evaluate()
    assert st.state == "SAFE_DEGRADED" and "book_deltas" in arch.paused and not st.backfill_allowed
    with pytest.raises(StorageBudgetExceeded, match="refused before start"):
        GuardedJob(g, "another backfill", est_total_bytes=int(1e6))


def test_free_space_still_falling_at_minimal_enters_safe_degraded(tmp_path):
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=17e9)
    assert g.evaluate().level == 2                       # within margin of the floor
    import time as _t
    now = int(_t.time() * 1000)
    with eng.begin() as c:                               # free disk fell 1 GB in the last 20 min anyway
        for i, f in enumerate((18e9, 17.6e9, 17.3e9, 17.0e9)):
            c.execute(text("INSERT OR REPLACE INTO storage_samples VALUES (:t,1,0,1,:f,'MINIMAL')"),
                      {"t": now - (3 - i) * 400_000, "f": int(f)})
    st = g.evaluate()
    assert st.level == 3 and any("still falling" in r for r in st.reasons)


def test_drop_reason_is_the_one_in_force_when_dropped(tmp_path):
    eng, arch, g = _guard(tmp_path, sqlite=6.5e9, free=100e9)
    g.evaluate()                                  # SAFE_DEGRADED: trades paused
    for _ in range(5):
        arch.put("trades", {"trade_id": "x"})
    g.evaluate()
    row = next(r for r in g.drop_log() if r["tbl"] == "trades")
    assert row["rows"] == 5 and "SAFE_DEGRADED" in row["reason"]


def test_simulation_never_persists_an_escalation(tmp_path):
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=100e9)
    g.evaluate()
    g.simulate(free_gb=14.0, minutes=1)
    st = g.evaluate()
    assert st.level == 3 and "book_deltas" in arch.paused       # applied while simulating
    assert g._get_control("__collection_level__") is None       # but never written
    g.simulation = None
    st = g.evaluate()
    assert st.level == 0 and not arch.paused


def test_backfill_allowed_at_reduced_never_at_minimal_or_safe(tmp_path):
    from kqt.storage.guard import GuardedJob, StorageBudgetExceeded
    eng, arch, g = _guard(tmp_path, sqlite=1e9, free=100e9)
    g._set_level(1, "test", "automatic")
    st = g.evaluate(record=False)
    assert st.level == 1 and st.backfill_allowed
    job = GuardedJob(g, "compact backfill", est_total_bytes=int(0.1e9))
    job.before_batch(int(1e6))
    g._set_level(2, "test", "automatic")
    with pytest.raises(StorageBudgetExceeded):
        job.before_batch(int(1e6))
    assert not g.evaluate(record=False).backfill_allowed


async def test_backfill_waits_out_rate_limits_instead_of_crashing(monkeypatch):
    import asyncio
    from kqt.kalshi.rest import KalshiAPIError
    from kqt.research import backfill as BF
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise KalshiAPIError(429, "too many requests")
        return {"ok": True}

    async def no_sleep(_):
        return None
    monkeypatch.setattr(BF.asyncio, "sleep", no_sleep)
    bf = BF.Backfill.__new__(BF.Backfill)
    bf.stats = {}
    assert await bf._with_429_backoff(flaky) == {"ok": True}
    assert bf.stats["rate_limited"] == 2


async def test_backfill_survives_transport_errors_and_5xx(monkeypatch):
    """Regression: a DNS blip (httpx.ConnectError) escaped the 429-only backoff and killed the backfill."""
    import httpx
    import pytest
    from kqt.kalshi.rest import KalshiAPIError
    from kqt.research import backfill as BF
    seq = [httpx.ConnectError("nodename nor servname provided"), httpx.ReadTimeout("slow"),
           KalshiAPIError(502, "bad gateway"), KalshiAPIError(429, "slow down")]

    async def flaky():
        if seq:
            raise seq.pop(0)
        return {"ok": True}

    async def no_sleep(_):
        return None
    monkeypatch.setattr(BF.asyncio, "sleep", no_sleep)
    bf = BF.Backfill.__new__(BF.Backfill)
    bf.stats = {}
    assert await bf._with_backoff(flaky) == {"ok": True}
    assert bf.stats["transient_errors"] == 3 and bf.stats["rate_limited"] == 1

    async def client_error():                          # 4xx other than 429 is a real error: no retry
        raise KalshiAPIError(404, "not found")
    with pytest.raises(KalshiAPIError) as ei:
        await bf._with_backoff(client_error)
    assert ei.value.status == 404

    async def dns_down():                              # exhaustion → KalshiAPIError (cf_day records it per hour)
        raise httpx.ConnectError("dns down")
    with pytest.raises(KalshiAPIError) as ei:
        await bf._with_backoff(dns_down)
    assert ei.value.status == 503


def test_event_ticker_generation_matches_kalshi_format():
    from datetime import datetime, timezone
    from kqt.research.backfill import Backfill
    assert Backfill.event_ticker("KXBTCD", datetime(2026, 11, 23, 22, tzinfo=timezone.utc)) == "KXBTCD-26NOV2317"   # EST
    assert Backfill.event_ticker("KXBTCD", datetime(2026, 7, 1, 18, tzinfo=timezone.utc)) == "KXBTCD-26JUL0114"     # EDT
    assert Backfill.event_ticker("KXHYPE", datetime(2026, 11, 23, 11, tzinfo=timezone.utc)) == "KXHYPE-26NOV2306"
