"""Paper-trading analytics (Phase E): equity curve, drawdown and attribution. Pure functions over the paper engine's
public position / order records. Strategy version for historical records uses the Stage 1 audit boundary."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone

from ..timefmt import et_date, et_dt


def _close_hour_et(p: dict) -> str:
    ct = p.get("close_time") or ""
    try:
        return et_dt(datetime.fromisoformat(ct.replace("Z", "+00:00"))).strftime("%H:00")
    except ValueError:
        return "?"


A11_LIVE_MS = 1795403977000  # 2026-11-23T03:19:37Z — runs before this used A-1.0 (STAGE1_REPORT §4)


def version_for(ts_ms: int | None) -> str:
    return "A-1.1" if (ts_ms or 0) >= A11_LIVE_MS else "A-1.0"


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _bucket(price: float | None) -> str:
    if price is None:
        return "unknown"
    return "<0.30" if price < 0.30 else "0.30–0.70" if price < 0.70 else "≥0.70"


def _group(rows: list[dict], key) -> dict:
    g: dict = defaultdict(lambda: {"n": 0, "wins": 0, "pnl": 0.0, "fees": 0.0, "cost": 0.0, "gains": 0.0, "losses": 0.0})
    for r in rows:
        k = key(r)
        x = g[k]
        pnl = _f(r.get("realized_pnl"))
        x["n"] += 1
        x["wins"] += pnl > 0
        x["pnl"] += pnl
        x["fees"] += _f(r.get("fees"))
        x["cost"] += _f(r.get("cost"))
        x["gains" if pnl > 0 else "losses"] += abs(pnl)
    out = {}
    for k, x in g.items():
        out[k] = {**{kk: (round(v, 2) if isinstance(v, float) else v) for kk, v in x.items()},
                  "win_rate": round(x["wins"] / x["n"], 3) if x["n"] else None,
                  "pnl_per_position": round(x["pnl"] / x["n"], 2) if x["n"] else None,
                  "return_on_cost": round(x["pnl"] / x["cost"], 4) if x["cost"] else None,
                  "profit_factor": round(x["gains"] / x["losses"], 2) if x["losses"] else None}
    return dict(sorted(out.items()))


def analytics(positions: list[dict], orders: list[dict], starting_capital: float, exposure_by_event: dict,
              marks: dict | None = None) -> dict:
    marks = marks or {}
    settled = sorted([p for p in positions if p.get("status") != "open" and p.get("closed_ts_ms")],
                     key=lambda p: p["closed_ts_ms"])
    open_ = [p for p in positions if p.get("status") == "open"]
    entry = {}
    for o in orders:                                     # average entry price per (ticker, side) from fills
        if _f(o.get("filled_qty")) > 0 and o.get("avg_price") is not None:
            entry.setdefault((o["ticker"], o["side"]), _f(o["avg_price"]))
    for p in settled + open_:
        p["_entry"] = entry.get((p["ticker"], p["side"]))
        p["_version"] = version_for(p.get("opened_ts_ms"))
    eq, peak, dd_max, curve, ddc, daily = starting_capital, starting_capital, 0.0, [], [], defaultdict(float)
    for p in settled:
        pnl = _f(p.get("realized_pnl"))
        eq += pnl
        peak = max(peak, eq)
        dd_max = max(dd_max, peak - eq)
        t = int(p["closed_ts_ms"] // 1000)
        curve.append([t, round(eq, 2)])
        ddc.append([t, round(eq - peak, 2)])
        daily[et_date(t)] += pnl
    pnl_all = [_f(p.get("realized_pnl")) for p in settled]
    gains, losses = sum(x for x in pnl_all if x > 0), -sum(x for x in pnl_all if x < 0)
    unreal = sum(_f(marks.get((p["ticker"], p["side"]))) for p in open_)
    st = Counter(o.get("status") for o in orders)
    rej = Counter((o.get("reject_reason") or "").split(":")[0] for o in orders if o.get("status") == "rejected")
    by_asset_open = defaultdict(float)
    for p in open_:
        by_asset_open[p.get("asset")] += _f(p.get("cost"))
    return {
        "summary": {"settled": len(settled), "open": len(open_), "realized_pnl": round(sum(pnl_all), 2),
                    "unrealized_mid": round(unreal, 2), "equity": round(eq + unreal, 2),
                    "wins": sum(x > 0 for x in pnl_all), "win_rate": round(sum(x > 0 for x in pnl_all) / len(pnl_all), 3)
                    if pnl_all else None, "profit_factor": round(gains / losses, 2) if losses else None,
                    "fees": round(sum(_f(p.get("fees")) for p in settled + open_), 2),
                    "max_drawdown": round(dd_max, 2), "capital_at_risk": round(sum(_f(p.get("cost")) for p in open_), 2),
                    "avg_pnl_per_position": round(sum(pnl_all) / len(pnl_all), 2) if pnl_all else None},
        "equity_curve": curve, "drawdown_curve": ddc,
        "daily_pnl": [[d, round(v, 2)] for d, v in sorted(daily.items())],
        "by_asset": _group(settled, lambda p: p.get("asset")),
        "by_version": _group(settled, lambda p: p["_version"]),
        "by_entry_price": _group(settled, lambda p: _bucket(p["_entry"])),
        "by_side": _group(settled, lambda p: p.get("side")),
        "by_close_hour_et": _group(settled, _close_hour_et),
        "orders": {"total": len(orders), "by_status": dict(st), "fill_rate": round((st.get("filled", 0) + st.get("partial", 0))
                                                                                     / len(orders), 3) if orders else None,
                   "top_reject_reasons": rej.most_common(6)},
        "exposure": {"by_asset": {k: round(v, 2) for k, v in by_asset_open.items()},
                     "by_event": {k: round(_f(v), 2) for k, v in exposure_by_event.items()}},
        "note": "Paper trading with real Kalshi quotes and simulated taker fills. A-1.1 is an UNVALIDATED control strategy.",
    }
