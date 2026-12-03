"""One-time migration: switch the SQLite archive to auto_vacuum=INCREMENTAL so rotated rows return disk space.

Safety:
  * refuses to run while the backend is up (port 8000 listening) or a rotation holds the lock
  * VACUUM writes a temporary copy of the live (post-rotation) database: requires
    free_disk - estimated_temp >= KQT_MIN_FREE_GB (15 GB) before starting
  * integrity_check before and after; row counts of every table compared before/after

  backend/.venv/bin/python scripts/storage_vacuum_migrate.py [--dry-run]
"""
import argparse
import fcntl
import os
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.config import get_settings  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()
s = get_settings()
db = Path(s.database_url.removeprefix("sqlite:///"))
gb = 1e9

with socket.socket() as sock:
    if sock.connect_ex(("127.0.0.1", 8000)) == 0:
        sys.exit("backend is running on :8000 — stop it first (VACUUM needs exclusive access)")
lock = open(ROOT / "data" / "parquet" / ".rotation.lock", "w")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit("a rotation is in progress — try again when it finishes")

c = sqlite3.connect(db)
page_size = c.execute("PRAGMA page_size").fetchone()[0]
pages = c.execute("PRAGMA page_count").fetchone()[0]
free_pages = c.execute("PRAGMA freelist_count").fetchone()[0]
mode = c.execute("PRAGMA auto_vacuum").fetchone()[0]
live_bytes = (pages - free_pages) * page_size
size_before = os.path.getsize(db)
disk_free = shutil.disk_usage(db.parent).free
est_temp = int(live_bytes * 1.1)
print(f"db {size_before / gb:.2f} GB, live data {live_bytes / gb:.2f} GB, free pages {free_pages * page_size / gb:.2f} GB, "
      f"auto_vacuum={mode}; disk free {disk_free / gb:.1f} GB; VACUUM temp ≈ {est_temp / gb:.2f} GB")
if disk_free - est_temp < s.kqt_min_free_gb * gb:
    sys.exit(f"refusing: VACUUM would take free disk below the {s.kqt_min_free_gb} GB floor")
if args.dry_run:
    sys.exit(0)
assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity_check failed before migration"
tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
counts_before = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
t0 = time.time()
c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
c.execute("PRAGMA auto_vacuum=INCREMENTAL")
c.execute("VACUUM")
c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity_check failed after migration"
counts_after = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
assert counts_before == counts_after, "row counts changed during VACUUM"
print(f"done in {time.time() - t0:.0f}s: auto_vacuum={c.execute('PRAGMA auto_vacuum').fetchone()[0]} (2 = incremental), "
      f"size {size_before / gb:.2f} GB -> {os.path.getsize(db) / gb:.2f} GB; row counts identical for {len(tables)} tables")
c.close()
