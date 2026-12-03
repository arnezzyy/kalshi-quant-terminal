"""P1 historical backfill — compact, resumable, storage-guarded.

Datasets (all under data/parquet/research/<dataset>/date=YYYY-MM-DD.parquet, counted by the storage guard):

  cf_minutes    official CF RTI per minute: close/high/low, n ticks, realized variance from 1-second log returns
                (preserves 1 s volatility information without storing ~3,600 ticks/hour)
  cf_settle     the 60 whole-second RTI values at close−60 s … close−1 s for every UTC hour (exact settlement inputs)
  markets       settled hourly markets: strike, rule verification, official result & expiration value
                (strikes within ±3 % of the expiration value, or with volume > 0)
  candles       1-minute top-of-book candles (yes bid/ask close, last price, volume, OI) for the ~20 strikes nearest
                the expiration value — Tier Q quotes; only for events after Kalshi's historical cutoff
                (batch endpoint); archived events are not fetched (per-market cost)

Every dataset runs inside a GuardedJob: estimate first, re-check storage before every day-batch, stop on any
policy breach. Progress is recorded in `backfill_state`, so interrupted runs resume without re-downloading.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import text

from ..config import BENCHMARK_INDEX, HOURLY_SERIES, Asset
from ..kalshi.models import parse_settlement_rule
from ..kalshi.rest import KalshiAPIError, KalshiREST, TokenBucket, cf_history
from ..storage.guard import GuardedJob, StorageBudgetExceeded, StorageGuard, estimate_backfill

log = logging.getLogger("kqt.backfill")

STATE_DDL = """CREATE TABLE IF NOT EXISTS backfill_state (
  dataset TEXT NOT NULL, part_key TEXT NOT NULL, status TEXT NOT NULL, rows INTEGER, bytes INTEGER,
  detail TEXT, ts_ms INTEGER, PRIMARY KEY (dataset, part_key))"""

ASSET_OF_INDEX = {v: k for k, v in BENCHMARK_INDEX.items()}
SERIES_ASSET = {s: a for a, ss in HOURLY_SERIES.items() for s in ss}
SCHEMAS = {
    "cf_minutes": pa.schema([("index_id", pa.string()), ("minute_ts", pa.int64()), ("close", pa.float64()),
                             ("high", pa.float64()), ("low", pa.float64()), ("n", pa.int64()), ("rv_1s", pa.float64())]),
    "cf_settle": pa.schema([("index_id", pa.string()), ("close_ts", pa.int64()), ("tick_ts", pa.int64()),
                            ("value", pa.float64())]),
    "markets": pa.schema([("ticker", pa.string()), ("event_ticker", pa.string()), ("series", pa.string()),
                          ("asset", pa.string()), ("strike_type", pa.string()), ("floor_strike", pa.float64()),
                          ("cap_strike", pa.float64()), ("close_ts", pa.int64()), ("result", pa.string()),
                          ("expiration_value", pa.float64()), ("volume", pa.float64()), ("rule_verified", pa.bool_()),
                          ("archived", pa.bool_())]),
    "candles": pa.schema([("ticker", pa.string()), ("end_ts", pa.int64()), ("yes_bid", pa.float64()),
                          ("yes_ask", pa.float64()), ("price", pa.float64()), ("volume", pa.float64()),
                          ("open_interest", pa.float64())]),
}
UNIT_BYTES = {"cf_minutes": 1_200, "cf_settle": 700, "markets": 1_200, "candles": 9_000}   # per index-hour / event


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


class Backfill:
    def __init__(self, engine, guard: StorageGuard, rest: KalshiREST, root: Path,
                 kalshi_rps: float = 3.0, cf_rps: float = 0.8):
        self.engine, self.guard, self.rest = engine, guard, rest
        self.root = Path(root) / "research"
        self.kbucket, self.cfbucket = TokenBucket(kalshi_rps), TokenBucket(cf_rps)
        self.stats: dict = {"requests": 0, "errors": 0}
        with engine.begin() as c:
            c.exec_driver_sql(STATE_DDL)

    # ------------------------------------------------------------------ bookkeeping
    def done(self, dataset: str, key: str) -> bool:
        with self.engine.connect() as c:
            r = c.execute(text("SELECT status FROM backfill_state WHERE dataset=:d AND part_key=:k"),
                          {"d": dataset, "k": key}).first()
        return r is not None and r[0] == "done"

    def progress(self, msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S', time.gmtime())} {msg} | req={self.stats.get('requests', 0)} "
              f"429={self.stats.get('rate_limited', 0)} live_waits={self.stats.get('live_waits', 0)}", flush=True)

    def mark(self, dataset: str, key: str, status: str, rows: int = 0, nbytes: int = 0, detail: str = "") -> None:
        with self.engine.begin() as c:
            c.execute(text("INSERT OR REPLACE INTO backfill_state VALUES (:d,:k,:s,:r,:b,:x,:t)"),
                      {"d": dataset, "k": key, "s": status, "r": rows, "b": nbytes, "x": detail[:500],
                       "t": int(time.time() * 1000)})

    def write(self, dataset: str, day: str, rows: list[dict], suffix: str = "") -> int:
        """Write one day partition atomically (temp → rename). Returns bytes written."""
        if not rows:
            return 0
        d = self.root / dataset / f"date={day}"
        d.mkdir(parents=True, exist_ok=True)
        final = d / f"part{suffix}.parquet"
        tmp = final.with_name(final.name + ".tmp")
        # explicit schema: an all-null column in one day must not become type NULL (breaks cross-file reads)
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMAS[dataset]), tmp, compression="zstd", compression_level=9)
        tmp.replace(final)
        return final.stat().st_size

    async def live_first(self) -> None:
        """Backfills defer to the live terminal: wait while its Kalshi REST health is failing (shared rate budget)."""
        import json as _j
        import urllib.request
        waited = 0
        while True:
            try:
                h = _j.load(urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=5))["health"]["kalshi_rest"]
                if h.get("ok"):
                    return
            except Exception:  # noqa: BLE001 — terminal down: nothing to protect, continue
                return
            self.stats["live_waits"] = self.stats.get("live_waits", 0) + 1
            await asyncio.sleep(60)
            waited += 60
            if waited > 3600:
                raise RuntimeError("live terminal REST unhealthy for >1 h; backfill stopping to protect it")

    async def _with_backoff(self, fn, *a, **k):
        """Outer retry for transient failures the REST client's short inner retries could not absorb:
        429s, 5xx, and transport errors (DNS blips, resets, timeouts). Long cool-downs; never competes with live.
        Exhaustion surfaces as KalshiAPIError so per-hour handlers (cf_day) can record it instead of crashing."""
        attempts = 10
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                return await fn(*a, **k)
            except KalshiAPIError as e:
                if e.status != 429 and e.status < 500:
                    raise
                key, why = ("rate_limited", "429") if e.status == 429 else ("transient_errors", f"HTTP {e.status}")
                last = e
            except httpx.TransportError as e:              # includes httpx.TimeoutException
                key, why = "transient_errors", f"transport {type(e).__name__}"
                last = e
            self.stats[key] = self.stats.get(key, 0) + 1
            wait = min(120, 15 * 2 ** attempt)
            self.progress(f"{why} → cooling down {wait}s (attempt {attempt + 1}/{attempts})")
            await asyncio.sleep(wait)
        status = last.status if isinstance(last, KalshiAPIError) else 503
        raise KalshiAPIError(status, f"persistent transient failure ({last!r}) — backfill stopping")

    _with_429_backoff = _with_backoff                     # back-compat alias

    async def _k(self, path: str, params: dict | None = None) -> dict:
        await self.kbucket.acquire()
        self.stats["requests"] += 1
        return await self._with_backoff(self.rest._request, "GET", path, params=params)

    # ------------------------------------------------------------------ estimates
    @staticmethod
    def plan(days: int, now: float | None = None, cutoff_ts: float | None = None) -> dict:
        now = now or time.time()
        hours = days * 24
        n_series = sum(len(v) for v in HOURLY_SERIES.values())
        events = hours * n_series
        cand_hours = min(hours, max(0, int((now - (cutoff_ts or now)) / 3600))) if cutoff_ts else hours
        units = {"cf_index_hour": hours * len(BENCHMARK_INDEX), "kalshi_event": events,
                 "candle_event": cand_hours * n_series}
        est_bytes = int(units["cf_index_hour"] * (UNIT_BYTES["cf_minutes"] + UNIT_BYTES["cf_settle"])
                        + units["kalshi_event"] * UNIT_BYTES["markets"] + units["candle_event"] * UNIT_BYTES["candles"])
        return {"days": days, "units": units, "est_bytes": est_bytes, "est_gb": round(est_bytes / 1e9, 3),
                "temp_bytes": 50_000_000, "requests": units["cf_index_hour"] + units["kalshi_event"]
                + units["candle_event"] * 2 + n_series * math.ceil(hours / 200)}

    # ------------------------------------------------------------------ CF official index
    async def cf_day(self, idx: str, day_start: float) -> tuple[list[dict], list[dict], list[str]]:
        minutes, settle, problems = [], [], []
        for h in range(24):
            hs = day_start + h * 3600
            await self.cfbucket.acquire()
            self.stats["requests"] += 1
            try:
                d = await self._with_backoff(cf_history, self.rest, idx, "HOUR", _iso(hs))
            except KalshiAPIError as e:
                problems.append(f"{_iso(hs)}: {e.status}")
                self.stats["errors"] += 1
                continue
            pts = sorted((int(x["time"]), float(x["value"])) for x in (d.get("data") or {}).get("payload") or []
                         if int(x["time"]) % 1000 == 0)
            if not pts:
                problems.append(f"{_iso(hs)}: empty")
                continue
            by_min: dict[int, list[tuple[int, float]]] = {}
            for t, v in pts:
                by_min.setdefault(t // 60000, []).append((t, v))
            prev_v = None
            for m in sorted(by_min):
                arr = by_min[m]
                vals = [v for _, v in arr]
                rv = 0.0
                seq = ([prev_v] if prev_v else []) + vals
                for a, b in zip(seq, seq[1:]):
                    rv += math.log(b / a) ** 2
                minutes.append({"index_id": idx, "minute_ts": m * 60000, "close": vals[-1], "high": max(vals),
                                "low": min(vals), "n": len(vals), "rv_1s": rv})
                prev_v = vals[-1]
            close_ms = int((hs + 3600) * 1000)            # contracts closing at the end of this hour
            win = [(t, v) for t, v in pts if close_ms - 60_000 <= t < close_ms]
            for t, v in win:
                settle.append({"index_id": idx, "close_ts": close_ms, "tick_ts": t, "value": v})
            if len(win) != 60:
                problems.append(f"{_iso(hs)}: settlement window has {len(win)}/60 ticks")
        return minutes, settle, problems

    async def run_cf(self, days: int, job: GuardedJob) -> dict:
        end = (time.time() // 86400) * 86400             # last complete UTC day
        out = {"days": 0, "rows": 0, "bytes": 0, "problems": 0}
        for i in range(days, 0, -1):
            ds = end - i * 86400
            day = _day(ds)
            todo = [idx for idx in BENCHMARK_INDEX.values() if not self.done("cf", f"{idx}:{day}")]
            if not todo:
                continue
            await self.live_first()
            job.before_batch(len(todo) * 24 * (UNIT_BYTES["cf_minutes"] + UNIT_BYTES["cf_settle"]))
            # indices fetched sequentially: concurrent bursts tripped the passthrough's throttle (2026-11-23)
            results = [await self.cf_day(idx, ds) for idx in todo]
            for idx, (mins, settle, problems) in zip(todo, results):
                b = self.write("cf_minutes", day, mins, f"-{idx}") + self.write("cf_settle", day, settle, f"-{idx}")
                self.mark("cf", f"{idx}:{day}", "done", len(mins) + len(settle), b, "; ".join(problems[:20]))
                out["rows"] += len(mins) + len(settle)
                out["bytes"] += b
                out["problems"] += len(problems)
            out["days"] += 1
            self.progress(f"cf {day} done ({len(todo)} indices)")
        return out

    # ------------------------------------------------------------------ Kalshi markets + candles
    async def settled_events(self, series: str, since_ts: float) -> list[dict]:
        evs, cursor = [], None
        while True:
            p = {"series_ticker": series, "status": "settled", "limit": 200, "min_close_ts": int(since_ts)}
            if cursor:
                p["cursor"] = cursor
            d = await self._k("/events", p)
            evs += d.get("events") or []
            cursor = d.get("cursor")
            if not cursor:
                break
        return evs

    @staticmethod
    def event_ticker(series: str, close_utc: datetime) -> str:
        """Kalshi hourly event tickers encode the close in New York time: SERIES-YYMONDDHH (e.g. KXBTCD-26NOV2317 =
        17:00 ET on 2026-11-23). Verified against live and archived events."""
        from zoneinfo import ZoneInfo
        t = close_utc.astimezone(ZoneInfo("America/New_York"))
        return f"{series}-{t.strftime('%y')}{t.strftime('%b').upper()}{t.strftime('%d%H')}"

    async def day_markets(self, series: str, day: str, cutoff_ts: float) -> dict[str, list[dict]]:
        """All settled markets of one series closing within one UTC day [00:00, 24:00), grouped by event.
        Live days: one time-filtered paginated query (the live endpoint honours min/max_close_ts — verified).
        Archived days: /historical/markets IGNORES the time filters (verified 2026-11-23: it streamed the whole
        series), so each hourly event is queried by its deterministic ticker instead."""
        lo = int(datetime.fromisoformat(day + "T00:00:00+00:00").timestamp())
        hi = lo + 86400
        out: dict[str, dict] = {}
        if lo >= cutoff_ts:
            cursor, pages = None, 0
            while True:
                p = {"series_ticker": series, "status": "settled", "limit": 1000, "min_close_ts": lo,
                     "max_close_ts": hi - 1}
                if cursor:
                    p["cursor"] = cursor
                d = await self._k("/markets", p)
                for m in d.get("markets") or []:
                    if lo <= datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")).timestamp() < hi:
                        out.setdefault(m["event_ticker"], {})[m["ticker"]] = m
                cursor = d.get("cursor")
                pages += 1
                if not cursor or pages > 50:             # hard stop: a day never needs 50 pages
                    break
        else:
            for h in range(24):                          # closes at 00:00 … 23:00 (half-open day window)
                close = datetime.fromtimestamp(lo + h * 3600, timezone.utc)
                ev = self.event_ticker(series, close)
                path = "/historical/markets" if close.timestamp() < cutoff_ts else "/markets"
                d = await self._k(path, {"event_ticker": ev, "limit": 1000})
                for m in d.get("markets") or []:
                    out.setdefault(m["event_ticker"], {})[m["ticker"]] = m
        return {ev: list(ms.values()) for ev, ms in out.items()}

    async def event_markets(self, ev: str, archived: bool) -> list[dict]:
        if archived:
            d = await self._k("/historical/markets", {"event_ticker": ev, "limit": 1000})
            return d.get("markets") or []
        return (await self._k("/markets", {"event_ticker": ev, "limit": 1000})).get("markets") or []

    async def run_kalshi(self, days: int, job: GuardedJob, candles: bool = True) -> dict:
        """Per (series, UTC day): ONE paginated market query (≤1,000 per page) — the hourly events are derived from
        the markets' event tickers, so the expensive /events listing is not used at all (it triggered sustained
        429s on 2026-11-23)."""
        cut = (await self._k("/historical/cutoff")).get("market_settled_ts")
        cutoff_ts = datetime.fromisoformat(cut.replace("Z", "+00:00")).timestamp() if cut else 0
        end = (time.time() // 86400) * 86400
        out = {"events": 0, "markets": 0, "candles": 0, "bytes": 0, "unverified_rules": 0, "skipped_archived_candles": 0}
        for series, asset in SERIES_ASSET.items():
            for i in range(days, -1, -1):
                day = _day(end - i * 86400)
                key = f"{series}:{day}"
                if self.done("kalshi", key):
                    continue
                await self.live_first()
                job.before_batch(24 * (UNIT_BYTES["markets"] + UNIT_BYTES["candles"]))
                mrows, crows = [], []
                grouped = await self.day_markets(series, day, cutoff_ts)
                day_evs = []
                for ev, ms_ in grouped.items():
                    ct = max((m.get("close_time") or "" for m in ms_), default="")
                    if ct:
                        day_evs.append({"event_ticker": ev, "strike_date": ct})
                for e in day_evs:
                    close_ts = datetime.fromisoformat(e["strike_date"].replace("Z", "+00:00")).timestamp()
                    archived = close_ts < cutoff_ts
                    ms = grouped.get(e["event_ticker"], [])
                    if not ms:
                        continue
                    ev_val = next((m.get("expiration_value") for m in ms if m.get("expiration_value")), None)
                    ev_f = float(ev_val) if ev_val not in (None, "") else None
                    keep = []
                    for m in ms:
                        lo, hi = m.get("floor_strike"), m.get("cap_strike")
                        k = lo if lo is not None else hi
                        near = ev_f is not None and k is not None and abs(float(k) / ev_f - 1) <= 0.03
                        traded = float(m.get("volume_fp") or m.get("volume") or 0) > 0
                        if near or traded:
                            keep.append(m)
                    for m in keep:
                        rule = parse_settlement_rule(m.get("rules_primary", ""), asset)
                        out["unverified_rules"] += 0 if rule.verified else 1
                        mrows.append({"ticker": m["ticker"], "event_ticker": e["event_ticker"], "series": series,
                                      "asset": asset.value, "strike_type": m.get("strike_type"),
                                      "floor_strike": m.get("floor_strike"), "cap_strike": m.get("cap_strike"),
                                      "close_ts": int(close_ts * 1000), "result": m.get("result"),
                                      "expiration_value": ev_f, "volume": float(m.get("volume_fp") or 0),
                                      "rule_verified": rule.verified, "archived": archived})
                    if candles and not archived and ev_f is not None:
                        near = sorted(keep, key=lambda m: abs(float(m.get("floor_strike") or m.get("cap_strike") or 0) - ev_f))[:20]
                        if near:
                            d = await self._k("/markets/candlesticks", {
                                "market_tickers": ",".join(m["ticker"] for m in near), "start_ts": int(close_ts - 3600),
                                "end_ts": int(close_ts), "period_interval": 1})
                            for mk in d.get("markets") or []:
                                for c in mk.get("candlesticks") or []:
                                    yb, ya, pr = c.get("yes_bid") or {}, c.get("yes_ask") or {}, c.get("price") or {}
                                    crows.append({"ticker": mk["market_ticker"], "end_ts": int(c["end_period_ts"]) * 1000,
                                                  "yes_bid": _f(yb.get("close_dollars") or yb.get("close")),
                                                  "yes_ask": _f(ya.get("close_dollars") or ya.get("close")),
                                                  "price": _f(pr.get("close_dollars") or pr.get("close")),
                                                  "volume": _f(c.get("volume_fp") or c.get("volume")),
                                                  "open_interest": _f(c.get("open_interest_fp") or c.get("open_interest"))})
                    elif archived:
                        out["skipped_archived_candles"] += 1
                    out["events"] += 1
                b = self.write("markets", day, mrows, f"-{series}") + self.write("candles", day, crows, f"-{series}")
                self.mark("kalshi", key, "done", len(mrows) + len(crows), b)
                self.progress(f"kalshi {key} done: {len(mrows)} markets, {len(crows)} candles")
                out["markets"] += len(mrows)
                out["candles"] += len(crows)
                out["bytes"] += b
        return out


def _f(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None
