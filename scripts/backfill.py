"""P1 historical backfill (compact, resumable, storage-guarded).

  backend/.venv/bin/python scripts/backfill.py --days 180 [--dry-run] [--only cf|kalshi] [--no-candles]

Always prints the disk estimate and the storage-policy capacity check first; refuses to start if it does not fit.
"""
import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from kqt.config import KalshiEnv, get_settings  # noqa: E402
from kqt.kalshi.rest import KalshiREST  # noqa: E402
from kqt.research.backfill import Backfill  # noqa: E402
from kqt.research.registry import Registry, migrate_from_live, research_engine  # noqa: E402
from kqt.storage.db import init_db, make_engine  # noqa: E402
from kqt.storage.guard import GuardedJob, StorageBudgetExceeded, StorageGuard, StoragePolicy  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--days", type=int, default=180)
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--only", choices=["cf", "kalshi"])
ap.add_argument("--no-candles", action="store_true")
ap.add_argument("--kalshi-rps", type=float, default=3.0)
args = ap.parse_args()

s = get_settings()
eng = make_engine(s.database_url)
init_db(eng)
data = ROOT / "data"
guard = StorageGuard(eng, data, data / "parquet", Path(s.database_url.removeprefix("sqlite:///")), StoragePolicy(
    target_gb=s.kqt_archive_target_gb, hard_gb=s.kqt_archive_hard_gb, min_free_gb=s.kqt_min_free_gb,
    warn_margin_gb=s.kqt_free_warn_margin_gb))
guard.extra_paths = (ROOT / "backend" / "data",)


async def main():
    rest = KalshiREST.from_settings(KalshiEnv.PROD, s)
    reng = research_engine()                # backfill bookkeeping lives in data/research.db, never the live DB
    Registry(reng)
    migrate_from_live(reng, eng)
    bf = Backfill(reng, guard, rest, data / "parquet", kalshi_rps=args.kalshi_rps)
    cut = (await rest._request("GET", "/historical/cutoff")).get("market_settled_ts")
    from datetime import datetime
    cutoff_ts = datetime.fromisoformat(cut.replace("Z", "+00:00")).timestamp()
    plan = Backfill.plan(args.days, cutoff_ts=cutoff_ts)
    st = guard.evaluate(record=False)
    ok, why = guard.check_capacity(plan["est_bytes"], plan["temp_bytes"])
    print(f"PLAN {args.days} days: ~{plan['requests']:,} requests, est. {plan['est_gb']} GB on disk "
          f"(+{plan['temp_bytes'] / 1e6:.0f} MB temp); units {plan['units']}")
    print(f"STORAGE now: L{st.level} {st.state}, archive {st.archive_bytes / 1e9:.2f} GB, free {st.free_bytes / 1e9:.1f} GB "
          f"→ capacity check: {'OK' if ok else 'REFUSED'} ({why}); backfill_allowed={st.backfill_allowed}")
    if args.dry_run or not ok or not st.backfill_allowed:
        await rest.close()
        return 0 if (args.dry_run and ok) else 2
    try:
        if args.only in (None, "cf"):
            job = GuardedJob(guard, "cf backfill", plan["units"]["cf_index_hour"] * 1900, 10_000_000)
            t0 = time.time()
            r = await bf.run_cf(args.days, job)
            print(f"CF done in {time.time() - t0:.0f}s: {r}", flush=True)
        if args.only in (None, "kalshi"):
            job = GuardedJob(guard, "kalshi backfill", plan["units"]["kalshi_event"] * 1200
                             + plan["units"]["candle_event"] * 9000, 10_000_000)
            t0 = time.time()
            r = await bf.run_kalshi(args.days, job, candles=not args.no_candles)
            print(f"KALSHI done in {time.time() - t0:.0f}s: {r}", flush=True)
    except StorageBudgetExceeded as e:
        print(f"STOPPED BY STORAGE GUARD: {e}", flush=True)
        return 3
    finally:
        print("requests:", bf.stats, flush=True)
        await rest.close()
    return 0


sys.exit(asyncio.run(main()))
