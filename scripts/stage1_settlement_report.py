"""Stage 1 paper-trading settlement verification (read-only).

Compares every paper position against Kalshi's OFFICIAL published result (fetched fresh from the production
REST API, independent of what the terminal recorded), recomputes payout and P&L after fees, groups by contract
and by event, and splits by the model version that generated each order.

Run:  backend/.venv/bin/python scripts/stage1_settlement_report.py
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from kqt.config import KalshiEnv, get_settings  # noqa: E402
from kqt.kalshi.rest import KalshiREST  # noqa: E402

# Code-version boundary established from audit_log startups + change history (see STAGE1_REPORT §4):
# runs started before 03:19:37 UTC used A-1.0 GARCH/MC logic (settlement-window fix already present).
A11_LIVE_MS = 1795403977000  # 2026-11-23T03:19:37Z


def model_version(order_row: dict) -> str:
    v = (order_row.get("data") or {}).get("model_version")
    if v:
        return v
    return "A-1.1" if order_row["created_ts_ms"] >= A11_LIVE_MS else "A-1.0"


async def main() -> None:
    db = sqlite3.connect(ROOT / "data" / "kqt.db")
    db.row_factory = sqlite3.Row
    orders = [dict(r) for r in db.execute("select * from paper_orders order by created_ts_ms")]
    for o in orders:
        o["data"] = json.loads(o["data"] or "{}")
    positions = [dict(r) for r in db.execute("select * from paper_positions")]
    rest = KalshiREST.from_settings(KalshiEnv.PROD, get_settings())
    official: dict[str, dict] = {}
    for ev in sorted({p["event_ticker"] for p in positions}):
        for m in await rest.get_markets(event_ticker=ev):
            official[m["ticker"]] = m
    await rest.close()

    # per (ticker, side): which model version(s) produced the fills
    versions = defaultdict(set)
    fills_by_key = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for o in orders:
        if Decimal(o["filled_qty"] or 0) > 0:
            versions[(o["ticker"], o["side"])].add(model_version(o))
            fills_by_key[(o["ticker"], o["side"])][0] += Decimal(o["filled_qty"])
            fills_by_key[(o["ticker"], o["side"])][1] += Decimal(o["fees"] or 0)

    rows, pending, mismatches = [], [], []
    for p in sorted(positions, key=lambda x: (x["event_ticker"], x["ticker"], x["side"])):
        m = official.get(p["ticker"], {})
        res = m.get("result") or ""
        qty, cost = Decimal(p["qty"]), Decimal(p["cost"])
        if res not in ("yes", "no"):
            pending.append(p["ticker"])
            continue
        payout = qty if p["side"] == res else Decimal(0)
        pnl = payout - cost
        recorded_ok = p["status"] == "settled" and Decimal(p["payout"] or -1) == payout and \
            Decimal(p["realized_pnl"] or 0) == pnl
        if not recorded_ok:
            mismatches.append(p["ticker"])
        rows.append({"event": p["event_ticker"], "ticker": p["ticker"], "side": p["side"], "qty": qty,
                     "cost": cost, "fees": Decimal(p["fees"]), "result": res,
                     "expiration_value": m.get("expiration_value"), "payout": payout, "pnl": pnl,
                     "terminal_recorded_ok": recorded_ok,
                     "version": "/".join(sorted(versions[(p["ticker"], p["side"])])) or "?"})

    print(f"positions: {len(positions)}  officially settled: {len(rows)}  pending: {len(pending)}")
    if pending:
        print("PENDING (no official result yet):", pending)
    print("\nBY CONTRACT")
    print(f"{'contract':34} {'side':4} {'qty':>5} {'cost':>8} {'fees':>6} {'result':6} {'payout':>7} {'P&L':>8} model  recorded")
    for r in rows:
        print(f"{r['ticker']:34} {r['side']:4} {r['qty']:>5} {r['cost']:>8} {r['fees']:>6} {r['result']:6} "
              f"{r['payout']:>7} {r['pnl']:>8} {r['version']:6} {'OK' if r['terminal_recorded_ok'] else 'MISMATCH'}")
    print("\nBY EVENT (official expiration value)")
    by_ev = defaultdict(list)
    for r in rows:
        by_ev[r["event"]].append(r)
    for ev, rs in by_ev.items():
        ev_val = rs[0]["expiration_value"]
        print(f"{ev:26} exp={ev_val:>12}  legs {len(rs):2}  cost {sum(r['cost'] for r in rs):>8}  "
              f"payout {sum(r['payout'] for r in rs):>7}  P&L {sum(r['pnl'] for r in rs):>8}  "
              f"wins {sum(1 for r in rs if r['pnl'] > 0)}/{len(rs)}")
    print("\nBY MODEL VERSION")
    for v in sorted({r["version"] for r in rows} | {"A-1.0", "A-1.1"}):
        rs = [r for r in rows if r["version"] == v]
        print(f"{v:6} positions {len(rs):2}  cost {sum((r['cost'] for r in rs), Decimal(0)):>8}  "
              f"fees {sum((r['fees'] for r in rs), Decimal(0)):>6}  P&L {sum((r['pnl'] for r in rs), Decimal(0)):>8}  "
              f"wins {sum(1 for r in rs if r['pnl'] > 0)} losses {sum(1 for r in rs if r['pnl'] <= 0)}")
    tot = lambda k: sum((r[k] for r in rows), Decimal(0))
    print(f"\nTOTAL  cost {tot('cost')}  fees {tot('fees')}  payout {tot('payout')}  net P&L after fees {tot('pnl')}")
    # maximum simultaneous exposure: +cost when a position opens, −cost when it settles (open → closed_ts)
    deltas = []
    for p in positions:
        deltas.append((p["opened_ts_ms"], Decimal(p["cost"])))
        if p["closed_ts_ms"]:
            deltas.append((p["closed_ts_ms"], -Decimal(p["cost"])))
    run, peak = Decimal(0), Decimal(0)
    for _, c in sorted(deltas, key=lambda x: (x[0], x[1])):   # releases before opens at equal timestamps
        run += c
        peak = max(peak, run)
    print(f"max simultaneous exposure (sum of max losses): {peak.quantize(Decimal('0.01'))}")
    print(f"terminal-recorded settlements matching official recomputation: {len(rows) - len(mismatches)}/{len(rows)}"
          + (f"  MISMATCHES: {mismatches}" if mismatches else ""))


asyncio.run(main())
