"""Rotate the SQLite backlog into verified Parquet (same code and lock as the live backend; safe to run while
the backend is up: whichever process holds the lock rotates, the other skips).

  backend/.venv/bin/python scripts/storage_rotate.py [--max-hours N]
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.config import get_settings  # noqa: E402
from kqt.storage.db import init_db, make_engine  # noqa: E402
from kqt.storage.replay import replay_equal_check  # noqa: E402
from kqt.storage.rotation import Rotator  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--max-hours", type=int, default=1000)
args = ap.parse_args()
eng = make_engine(get_settings().database_url)
init_db(eng)
root = ROOT / "data" / "parquet"
rot = Rotator(eng, root, replay_check=lambda s, h, p: replay_equal_check(eng, root, s.table, h, p))
rot.recover()
done = 0
while done < args.max_hours:
    t0 = time.time()
    res = rot.run_once(max_hours=1)
    if res.get("skipped"):
        print("lock held by the backend's rotator; retrying in 30 s", flush=True)
        time.sleep(30)
        continue
    if res["hours_this_pass"] == 0:
        break
    done += 1
    print(f"rotated hour #{done}: total rows {res['rows_rotated']:,}, parquet bytes {res['bytes_written']:,}, "
          f"{time.time() - t0:.0f}s, errors={res['last_error']}", flush=True)
    if res["last_error"]:
        break
print("final:", rot.stats, flush=True)
