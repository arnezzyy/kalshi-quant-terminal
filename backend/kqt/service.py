"""Terminal: wires market data, models, the unified decision engine, paper trading, news and notifications.

Background workers (asyncio tasks):
  archiver · kalshi_ws · discovery · signals · volatility · settlement · news · coinbase_ref · book_snapshots
  · health · implied_vol · rest_book_fallback (only when the Kalshi WS is unavailable)
"""
from __future__ import annotations

import asyncio
import json
import sys
import logging
import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from pathlib import Path

import httpx
import numpy as np
import websockets

from .config import BENCHMARK_INDEX, HOURLY_SERIES, Asset, KalshiEnv, Settings
from .decision.engine import Decision, EngineParams, decide
from .decision.fees import FeeModel, fee_model_for_series
from .kalshi.models import Market, market_from_api
from .kalshi.rest import KalshiAPIError, KalshiREST, cf_history
from .kalshi.ws import KalshiWS
from .marketdata import volatility as V
from .marketdata.benchmark import INDEX_TO_ASSET, BenchmarkStore, BenchTick, ReferencePrices, RefTick
from .marketdata.orderbook import OrderBook
from .news.pipeline import NewsStore, load_calendar, poll_feeds
from .notify.notifier import Notification, Notifier, opportunity_notification
from .paper.engine import PaperEngine
from .risk.limits import AnalysisRisk, Exposure, RiskLimits, RiskManager, is_account_state_reason
from .config import PROJECT_ROOT
from .storage.db import Archiver, init_db, integrity_report, make_engine
from .storage.guard import StorageGuard, StoragePolicy
from .storage.replay import replay_equal_check
from .storage.netting import DeltaNetter
from .storage.rotation import Rotator
from .strategies import cross_strike, microstructure, mispricing, momentum
from . import analysis as AN
from .classify import classify, mark_related
from .confidence import assess as assess_confidence
from .explain import explain as explain_signal
from .kalshi.links import VERIFIED_NOTE, kalshi_event_url
from .notify.alerts import AlertEngine, in_quiet_hours
from .settings_store import SettingsStore
from .timefmt import et_time, utc_reset_et
from .strategies.base import StrategyOutput
from .strategies.digital import VERSION as A_VERSION
from .strategies.digital import WindowState, price_contract, simulate_average_t
from .util import D, ssl_context

log = logging.getLogger("kqt.service")

COINBASE_PRODUCTS = {Asset.BTC: "BTC-USD", Asset.ETH: "ETH-USD", Asset.SOL: "SOL-USD", Asset.XRP: "XRP-USD",
                     Asset.HYPE: "HYPE-USD"}


KIND_CATEGORY = {"opportunity": "experimental", "watchlist": "watchlist", "opportunity_improved": "improved",
                 "opportunity_invalid": "invalid", "opportunity_expired": "invalid", "signal_change": "invalid", "fill": "fills", "reject": "rejects",
                 "cancel": "rejects", "settlement": "settlements", "market_move": "market_moves", "news": "news",
                 "feed": "feed", "stale": "stale", "risk": "risk", "storage": "storage"}


def data_dir_for(database_url: str) -> Path:
    """Directory for settings/secrets/research bookkeeping: next to the SQLite database (data/ in production; a temp
    dir in tests, so tests can never read or write the live settings)."""
    if database_url.startswith("sqlite:///"):
        return Path(database_url.removeprefix("sqlite:///")).resolve().parent
    return PROJECT_ROOT / "data"


def contract_title(m) -> str:
    raw = m.raw or {}
    if raw.get("title") or raw.get("yes_sub_title"):
        return " — ".join(x for x in (raw.get("title"), raw.get("yes_sub_title")) if x)
    when = et_time(m.close_time) if m.close_time else ""
    if m.strike_type == "between":
        return f"{m.asset.value} {m.floor_strike}–{m.cap_strike} at {when}"
    if m.strike_type.startswith("greater"):
        return f"{m.asset.value} above {m.floor_strike} at {when}"
    return f"{m.asset.value} below {m.cap_strike} at {when}"


def _side_detail(d) -> dict | None:
    """Fees, slippage (avg fill vs best ask), return on risk for the side the engine evaluates as better."""
    if d is None or (d.yes is None and d.no is None):
        return None
    se = (d.yes if d.side == "yes" else d.no) if d.side else max(
        [x for x in (d.yes, d.no) if x is not None], key=lambda x: float(x.cons_ev_per_contract or -9))
    slip = None
    if se.avg_price is not None and se.best_ask is not None:
        slip = round(float(se.avg_price) - float(se.best_ask), 4)
    return {"side": se.side, "best_ask": se.best_ask, "avg_price": se.avg_price, "qty": se.qty,
            "fees_total": se.fees_total, "slippage": slip, "cash_out": se.cash_out,
            "ev_per_contract": se.ev_per_contract, "cons_ev_per_contract": se.cons_ev_per_contract,
            "return_on_risk": se.return_on_risk, "depth_at_ask": se.depth_at_ask, "prob": se.prob,
            "prob_conservative": se.prob_conservative, "feasible": se.feasible, "reasons": se.reasons[:3]}


def tier_counts(classes: dict) -> dict:
    out = {"VALIDATED": 0, "EXPERIMENTAL": 0, "WATCHLIST": 0, "NO_TRADE": 0}
    for r in classes.values():
        out[r["tier"]] = out.get(r["tier"], 0) + 1
    return out


def load_validated_strategies() -> set:
    """(strategy, version) pairs whose research-registry status is validated-*. Empty today (Stage 2: 0/15)."""
    try:
        from sqlalchemy import text as _t
        from .research.registry import research_engine
        with research_engine().connect() as c:
            rows = c.execute(_t("SELECT name, version FROM strategies WHERE status LIKE 'validated%'")).fetchall()
        return {(r[0], r[1]) for r in rows}
    except Exception as e:  # noqa: BLE001
        log.warning("validated-strategy lookup failed (treated as none): %r", e)
        return set()


def load_research_brief() -> dict:
    """Per-asset Stage 2 / 2.5 evidence for the raw A model, shown as 'historical strategy reliability'."""
    import glob
    out: dict = {}
    R = PROJECT_ROOT / "data" / "parquet" / "research" / "reports"
    try:
        reps = sorted(glob.glob(str(R / "stage2_2*.json")))
        if reps:
            r = json.loads(Path(reps[-1]).read_text())
            for a, x in r.get("assets", {}).items():
                tq = x.get("tier_q") or {}
                sel = tq.get("selection_raw_model") or {}
                bt = (tq.get("backtests") or {}).get("S_raw_model") or {}
                out[a] = {"source": Path(reps[-1]).name,
                          "selection": {"n": sel.get("n"), "predicted_edge": sel.get("predicted_edge"),
                                        "realized_edge_ci": sel.get("realized_edge_ci")},
                          "backtest": {k: bt.get(k) for k in ("trades", "total", "profit_factor", "predicted_edge_mean",
                                                               "realized_edge_mean")},
                          "verdict": (r.get("acceptance") or {}).get(f"{a}:S_raw_model", {}).get("verdict")}
        diags = sorted(glob.glob(str(R / "stage2x_diag_*.json")))
        if diags:
            d = json.loads(Path(diags[-1]).read_text())
            for a, x in d.get("assets", {}).items():
                b = x.get("B_beta_liquid_fresh60s") or {}
                out.setdefault(a, {})["beta_fresh"] = None if b.get("insufficient") else \
                    {k: b.get(k) for k in ("point", "lo", "hi")}
    except Exception as e:  # noqa: BLE001
        log.warning("research brief unavailable: %r", e)
    return out


def recent_alert_history(engine, limit: int = 200, kind: str | None = None, tier: str | None = None,
                         ticker: str | None = None) -> list[dict]:
    from sqlalchemy import select
    from .storage import schema as S
    t = S.alert_history
    q = select(t).order_by(t.c.id.desc()).limit(limit)
    if kind:
        q = q.where(t.c.kind == kind)
    if tier:
        q = q.where(t.c.tier == tier)
    if ticker:
        q = q.where(t.c.ticker == ticker)
    with engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(q)]


def hist_append(dq: deque, row: tuple, heartbeat_s: int = 30) -> bool:
    """Append a (ts, bid, ask, prob, imbalance) point only when something visible changed, or as a heartbeat.
    Appending every signal cycle for ~2,300 markets filled ~9 M tuples (~1 GB, GC-heavy) — 2026-11-25 monitor."""
    if dq:
        last = dq[-1]
        same = (last[1] == row[1] and last[2] == row[2]
                and _round_or_none(last[3], 4) == _round_or_none(row[3], 4)
                and _round_or_none(last[4], 2) == _round_or_none(row[4], 2))
        if same and row[0] - last[0] < heartbeat_s:
            return False
    dq.append(row)
    return True


def _round_or_none(x, d):
    return None if x is None else round(x, d)


def prune_expired_mc(cache: dict, now_s: float) -> int:
    """Drop Monte-Carlo settlement samples for (asset, close_ts) keys whose close time has passed."""
    dead = [k for k in cache if k[1] < now_s - 60]
    for k in dead:
        cache.pop(k, None)
    return len(dead)


def prune_ticker_histories(keep: set, *histories: dict) -> int:
    """Remove every key not in `keep` from each per-ticker history dict. Returns the number of entries removed."""
    n = 0
    for h in histories:
        for t in [t for t in h if t not in keep]:
            h.pop(t, None)
            n += 1
    return n


@dataclass
class FeedHealth:
    name: str
    ok: bool = False
    detail: str = "not started"
    since_ts: float = field(default_factory=time.time)


class Terminal:
    def __init__(self, settings: Settings, *, start_network: bool = True):
        self.s = settings
        self.start_network = start_network
        self.started_ts = time.time()
        self.engine = make_engine(settings.database_url)
        init_db(self.engine)
        self.archiver = Archiver(self.engine)
        # ---- storage policy: rotation to Parquet, guard (budget / free-disk floor), retention manager ----
        self.data_dir = PROJECT_ROOT / "data"
        self.parquet_root = self.data_dir / "parquet"
        db_url = settings.database_url
        self.sqlite_path = Path(db_url.removeprefix("sqlite:///")) if db_url.startswith("sqlite:///") else None
        self.rotator = Rotator(self.engine, self.parquet_root,
                               replay_check=lambda spec, hour, tmp: replay_equal_check(
                                   self.engine, self.parquet_root, spec.table, hour, tmp))
        self.guard = StorageGuard(self.engine, self.data_dir, self.parquet_root, self.sqlite_path, StoragePolicy(
            target_gb=settings.kqt_archive_target_gb, hard_gb=settings.kqt_archive_hard_gb,
            min_free_gb=settings.kqt_min_free_gb, warn_margin_gb=settings.kqt_free_warn_margin_gb,
            detail_retention_hours=settings.kqt_detail_retention_hours,
            auto_delete_detail=settings.kqt_retention_auto_delete_detail), archiver=self.archiver)
        # the pre-path-fix Stage 1 archive (static, kept until you decide) counts toward the budget too
        self.guard.extra_paths = (PROJECT_ROOT / "backend" / "data",)
        self.focus_k = settings.kqt_focus_per_event
        self.archive_deltas = True
        self.archive_notrade = True
        self.config_hash = self.archiver.record_config(settings.public_view())
        self.md_env = settings.kqt_market_data_env
        self.rest = KalshiREST.from_settings(self.md_env, settings)
        self.rest_demo = KalshiREST.from_settings(KalshiEnv.DEMO, settings) if self.md_env is KalshiEnv.PROD else None
        self.ws = KalshiWS(self.md_env, self.rest.signer, self._on_ws)
        self.ws.set_indices(set(BENCHMARK_INDEX.values()))
        self.http = httpx.AsyncClient(timeout=15)
        self.books: dict[str, OrderBook] = {}
        self.markets: dict[str, Market] = {}
        self.series_meta: dict[str, dict] = {}
        self.fee_models: dict[str, FeeModel] = {}
        self.bench = BenchmarkStore()
        self.ref = ReferencePrices()
        self.flow = microstructure.FlowTracker()
        self.notifier = Notifier(settings.telegram_bot_token, settings.telegram_chat_id, self.archiver, self.http)
        self.data_dir = data_dir_for(settings.database_url)
        self.store = SettingsStore(self.data_dir, settings.telegram_bot_token, settings.telegram_chat_id)
        self.notifier.configure(self.store.secret("telegram_bot_token"), self.store.secret("telegram_chat_id"),
                                self.store.secret("discord_webhook_url"))
        self.notifier.router = self._route
        self.alerts = AlertEngine()
        self.classes: dict[str, dict] = {}                 # ticker -> classification record (current cycle)
        self.conditions: dict[str, dict] = {}              # asset -> market-condition analysis
        self.cross_corr: dict = {}
        self.validated = load_validated_strategies()
        self.research_brief = load_research_brief()
        self.alert_cycle_ms: float | None = None
        self.exchange: dict = {"trading_active": None, "checked_ts": None, "note": None}
        self._paused_logged: dict[str, str] = {}
        self._screen_logged: dict[str, str] = {}
        self.paused_entries = 0
        self.tg_bot = None
        self.nightly_backfill: dict = {"last_run": None, "last_result": None, "running": False}
        self.hypotheses = None
        try:
            from .research.hypotheses import HypothesisRegistry, load_spec_files
            from .storage.db import make_engine as _me
            self.hypotheses = HypothesisRegistry(_me(f"sqlite:///{self.data_dir / 'research.db'}"))
            for spec in load_spec_files():                    # seeds/updates DRAFTS only; never freezes
                self.hypotheses.upsert_draft(spec)
        except Exception as e:  # noqa: BLE001
            log.warning("hypothesis registry unavailable: %r", e)
        try:
            self.notifier.load_history(recent_alert_history(self.engine, 200))
        except Exception as e:  # noqa: BLE001
            log.warning("alert history restore failed: %r", e)
        self.risk = RiskManager(RiskLimits(
            capital=settings.kqt_paper_capital, per_position_pct=settings.kqt_risk_per_position_pct,
            per_position_usd=settings.kqt_risk_per_position_usd, event_pct=settings.kqt_risk_event_pct,
            event_usd=settings.kqt_risk_event_usd, daily_loss_pct=settings.kqt_risk_daily_loss_pct,
            daily_loss_usd=settings.kqt_risk_daily_loss_usd,
            correlated_crypto_pct=settings.kqt_risk_correlated_crypto_pct,
            no_open_within_s=settings.kqt_no_open_within_s))
        self.risk_default_daily_pct = self.risk.limits.daily_loss_pct
        self.risk_caps = {"per_position_usd": self.risk.limits.per_position_usd, "event_usd": self.risk.limits.event_usd,
                          "daily_loss_usd": self.risk.limits.daily_loss_usd}
        self.apply_settings()
        self.analysis_risk = AnalysisRisk(self.risk.limits)        # shares (tighten-only) limits for illustrative size
        self.params = EngineParams(uncertainty_k=settings.kqt_uncertainty_k, min_net_edge=settings.kqt_min_net_edge,
                                   max_spread=settings.kqt_max_spread, min_depth=settings.kqt_min_depth_contracts,
                                   max_book_age_s=settings.kqt_max_book_staleness_s,
                                   max_benchmark_age_s=settings.kqt_max_benchmark_staleness_s)
        self.paper = PaperEngine(self.fee_for_series, self.risk, self.archiver, self.notifier,
                                 latency_ms=settings.kqt_paper_latency_ms, starting_capital=settings.kqt_paper_capital)
        self.paper.load(self.engine)
        self.news = NewsStore()
        self.calendar = load_calendar()
        self.vol: dict[Asset, V.VolEstimate] = {}
        self.ref_minutes: dict[Asset, tuple[np.ndarray, np.ndarray]] = {}
        self.vol_source_note: dict[Asset, str] = {}
        self.implied: dict[str, dict] = {}
        self.decisions: dict[str, Decision] = {}        # EXECUTION decisions (paper-order authorization)
        self.signals: dict[str, Decision] = {}          # ANALYSIS decisions (account-state independent)
        self.exec_block: dict[str, list[str]] = {}      # ticker -> account-state reasons blocking paper execution
        self.model_outputs: dict[str, dict] = {}
        self.cross_outputs: list[StrategyOutput] = []
        self.momentum: dict[Asset, dict] = {}
        # ticker -> (ts, bid, ask, prob, imbalance); change-only + 30 s heartbeat (see hist_append)
        self.price_hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=3000))
        self.trades_hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=1000))
        self._last_archived_decision: dict[str, tuple[str, float]] = {}
        self.signal_events: dict[str, deque] = defaultdict(lambda: deque(maxlen=200))  # ticker -> (ts, action, side, cons_ev)
        self._mc_cache: dict[tuple, tuple[float, np.ndarray]] = {}
        self._settled: set[str] = set()
        self._opp_keys: set[str] = set()
        self.health: dict[str, FeedHealth] = {n: FeedHealth(n) for n in
                                              ("kalshi_rest", "kalshi_ws", "benchmark", "coinbase_ref", "news")}
        self.auth_check: dict[str, dict] = {}
        self.discovery_info: dict = {}
        self.signal_cycle_ms: float | None = None
        self.errors: deque = deque(maxlen=100)
        self.tasks: list[asyncio.Task] = []
        self.listeners: list[asyncio.Queue] = []
        self.opportunities: list[Decision] = []
        self.focus: set[str] = set()                       # markets whose full depth is archived
        self._discover_wakeup = asyncio.Event()
        self.shadow_var_1m: dict = {}
        self.shadow_cfg = self._load_shadow_cfg()           # experimental models: logged only, NEVER trade
        self._summary_state: dict[str, tuple] = {}
        self.delta_counts: dict[str, int] = {}             # live delta counts per market (all markets)
        self.netter = DeltaNetter(settings.kqt_archive_delta_net_ms)   # archive-side netting (live books exact)
        self._rotate_proc = None
        self.rotation_runs = 0
        # Storage policy is enforced BEFORE any worker starts or anything is written: a restart can never bypass
        # the persisted collection level.
        self.guard.evaluate()
        self.apply_collection_level()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.archiver.put("audit_log", {"ts_ms": _ms(), "kind": "startup",
                                        "data": {"config_hash": self.config_hash, "mode": self.s.kqt_mode.value,
                                                 "live_trading_enabled": False}})
        workers = [self.archiver.run(), self._signals_loop(), self._health_loop(), self._storage_loop(),
                   self._analysis_loop(), self._nightly_backfill_loop()]
        if self.start_network:
            from .notify.telegram_bot import TelegramBot
            self.tg_bot = TelegramBot(self)
            workers.append(self.tg_bot.run())
        if self.start_network:
            workers += [self.ws.run(), self._discovery_loop(), self._vol_loop(), self._settlement_loop(),
                        self._news_loop(), self._coinbase_loop(), self._snapshot_loop(), self._implied_loop(),
                        self._rest_book_fallback_loop(), self._auth_check()]
        for w in workers:
            self.tasks.append(asyncio.create_task(self._supervise(w)))

    async def _supervise(self, coro) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("worker crashed")
            self.errors.appendleft({"ts": time.time(), "error": repr(e)[:300]})

    async def stop(self) -> None:
        await self.ws.stop()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.archiver.flush()
        await self.rest.close()
        if self.rest_demo:
            await self.rest_demo.close()
        await self.http.aclose()

    def fee_for_series(self, series_ticker: str) -> FeeModel:
        fm = self.fee_models.get(series_ticker)
        if fm is None:
            fm = fee_model_for_series(self.series_meta.get(series_ticker), self.s.kqt_fee_taker_coef,
                                      self.s.kqt_fee_maker_coef, self.s.kqt_balance_precision)
            self.fee_models[series_ticker] = fm
        return fm

    # ------------------------------------------------------------------ auth check (read-only)
    async def _auth_check(self) -> None:
        for env, client in ((self.md_env, self.rest), (KalshiEnv.DEMO, self.rest_demo)):
            if client is None:
                continue
            if not client.authenticated:
                self.auth_check[env.value] = {"ok": False, "detail": "no credentials configured"}
                continue
            try:
                bal = await client.get_balance()
                self.auth_check[env.value] = {"ok": True, "detail": "GET /portfolio/balance OK",
                                              "balance_dollars": bal.get("balance_dollars"),
                                              "ts": time.time()}
            except Exception as e:  # noqa: BLE001
                self.auth_check[env.value] = {"ok": False, "detail": repr(e)[:200]}
        # CF Benchmarks history warm start (official index values, requires entitlement)
        if self.rest.authenticated:
            await self._cf_warm_start()

    async def _cf_warm_start(self, hours: int = 6) -> None:
        """Official CF RTI history via Kalshi's passthrough (requires `timestamp`; returns ~5 Hz ticks per hour).
        Only whole-second ticks are kept: they are exactly the values Kalshi's settlement average uses."""
        from datetime import datetime, timedelta, timezone
        start_hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        stamps = [(start_hour - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S.000Z") for h in range(hours, -1, -1)]
        for asset, idx in BENCHMARK_INDEX.items():
            try:
                ticks: list[BenchTick] = []
                for ts in stamps:
                    data = await cf_history(self.rest, idx, "HOUR", ts)
                    payload = (data.get("data") or {}).get("payload") or []
                    for row in payload if isinstance(payload, list) else []:
                        t, v = row.get("time"), row.get("value")
                        if t is None or v is None or int(t) % 1000 != 0:
                            continue
                        ticks.append(BenchTick(idx, int(t), float(v), None, None, _ms(), None))
                if ticks:
                    ser = self.bench.series[idx]
                    merged = {t.source_ts_ms: t for t in ticks}
                    for t in ser.ticks:
                        merged[t.source_ts_ms] = t  # live WS ticks win on overlap
                    ser.ticks.clear()
                    for k in sorted(merged):
                        ser.ticks.append(merged[k])
                    self.vol_source_note[asset] = (f"official CF history warm start: {len(ticks)} one-second ticks "
                                                   f"over {hours}h + live feed")
                    for t in ticks:
                        self.archiver.put("benchmark_ticks", {"index_id": idx, "source_ts_ms": t.source_ts_ms,
                                                              "value": t.value, "avg60": None, "avg60_window": None,
                                                              "sending_ts_ms": None, "recv_ts_ms": t.recv_ts_ms})
                else:
                    self.vol_source_note[asset] = "CF history: empty/unknown payload"
            except Exception as e:  # noqa: BLE001
                self.vol_source_note[asset] = f"CF history unavailable: {repr(e)[:120]}"

    # ------------------------------------------------------------------ discovery
    def request_discovery(self) -> None:
        """Lifecycle messages only REQUEST a discovery; the loop coalesces them (single flight, ≥10 s apart).
        Previously every 'created' message spawned a full discovery task — ~200 per hourly rollover — which
        produced request storms and sustained HTTP 429 rate limiting (found 2026-11-23)."""
        self._discover_wakeup.set()

    async def _discovery_loop(self) -> None:
        last = 0.0
        while True:
            wait = max(0.0, 10.0 - (time.time() - last))
            if wait:
                await asyncio.sleep(wait)
            last = time.time()
            self._discover_wakeup.clear()
            try:
                failed = await self.discover()
                if failed:
                    self._health("kalshi_rest", False, f"discovery partial: {len(failed)} series failed ({failed[0][1][:80]})")
                else:
                    self._health("kalshi_rest", True, "discovery OK")
                await self._check_exchange_open()
            except Exception as e:  # noqa: BLE001
                self._health("kalshi_rest", False, f"discovery failed: {repr(e)[:160]}")
            try:
                await asyncio.wait_for(self._discover_wakeup.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass

    async def _check_exchange_open(self) -> None:
        """When discovery finds no live markets, ask Kalshi whether trading is closed (e.g. the weekly Thursday
        maintenance window) so the dashboard can say so instead of looking broken. Read-only GET."""
        live = (self.discovery_info or {}).get("live_markets", 0)
        if live:
            if self.exchange.get("trading_active") is False:
                self.exchange = {"trading_active": True, "checked_ts": time.time(), "note": None}
            return
        try:
            st = await self.rest._request("GET", "/exchange/status")
        except Exception as e:  # noqa: BLE001
            self.exchange = {"trading_active": None, "checked_ts": time.time(), "note": f"status unavailable: {e!r}"[:120]}
            return
        active = bool(st.get("trading_active"))
        note = None if active else "Kalshi reports trading inactive (scheduled maintenance / closed); no markets listed."
        was = self.exchange.get("trading_active")
        self.exchange = {"trading_active": active, "checked_ts": time.time(), "note": note}
        if not active and was is not False:
            asyncio.ensure_future(self.notifier.send(Notification(
                "feed", "Kalshi exchange closed", note + " Monitoring resumes automatically when markets reopen.",
                dedupe_key=f"exchange_closed:{int(time.time() // 3600)}", severity="info"), ttl_s=3600))

    async def discover(self) -> list:
        now = time.time()
        found: dict[str, Market] = {}
        info = {}
        failed: list[tuple[str, str]] = []
        for asset, series_list in HOURLY_SERIES.items():
            for series in series_list:
                if series not in self.series_meta:
                    try:
                        self.series_meta[series] = await self.rest.get_series(series)
                        self.fee_models.pop(series, None)
                    except KalshiAPIError as e:
                        if e.status == 404:
                            self.series_meta[series] = {"missing": True}
                        continue
                if self.series_meta[series].get("missing"):
                    continue
                try:
                    events = await self.rest.get_events(series_ticker=series, status="open", limit=50)
                except Exception as e:  # noqa: BLE001 — one failing series must not abort the whole pass
                    failed.append((series, repr(e)))
                    continue
                # hourly contracts: the events closing within the next ~2 hours (current + next for rollover)
                upcoming = []
                for e in events:
                    sd = e.get("strike_date")
                    if not sd:
                        continue
                    ts = _iso_ts(sd)
                    if now - 60 < ts <= now + 2 * 3600 + 60:
                        upcoming.append((ts, e))
                upcoming.sort(key=lambda x: x[0])
                info[series] = [e["event_ticker"] for _, e in upcoming]
                for _, e in upcoming[:2]:
                    try:
                        ev_markets = await self.rest.get_markets(event_ticker=e["event_ticker"])
                    except Exception as ex:  # noqa: BLE001
                        failed.append((series, repr(ex)))
                        continue
                    for m in ev_markets:
                        mk = market_from_api(m, asset, series)
                        found[mk.ticker] = mk
        # merge: keep markets that are awaiting settlement or still held
        keep = {t: m for t, m in self.markets.items()
                if t not in found and (t in self.paper.open_tickers() or
                                       (m.close_ts and now - m.close_ts < 1800 and t not in self._settled))}
        for t, m in found.items():
            old = self.markets.get(t)
            if old is None:
                self.archiver.put("markets", self._market_row(m, first=True))
            self.markets[t] = m
        failed_series = {fs for fs, _ in failed}
        for t in list(self.markets):
            # never drop markets of a series whose request failed this pass (absence ≠ delisted)
            if t not in found and t not in keep and self.markets[t].series_ticker not in failed_series:
                self.markets.pop(t)
                self.books.pop(t, None)
        for t in found:
            self.books.setdefault(t, OrderBook(t))
        # Positions in markets that already closed (e.g. across a restart) must still be tracked to settlement.
        for t in self.paper.open_tickers() - set(self.markets):
            try:
                raw = await self.rest.get_market(t)
                pos = next(p for (tk, _), p in self.paper.positions.items() if tk == t and p.status == "open")
                self.markets[t] = market_from_api(raw, Asset(pos.asset), (raw.get("event_ticker") or t).split("-")[0])
                self.books.setdefault(t, OrderBook(t))
            except Exception as e:  # noqa: BLE001
                self.errors.appendleft({"ts": time.time(), "error": f"reload open-position market {t}: {e!r}"[:200]})
        # drop per-ticker histories of markets no longer tracked: unbounded growth across hourly rollovers made full
        # GC passes block the event loop for seconds (API unresponsive after ~2 days uptime, 2026-11-25)
        self.history_pruned = prune_ticker_histories(
            set(self.markets), self.price_hist, self.trades_hist, self.flow.deltas, self.flow.trades,
            self.decisions, self.model_outputs, self._last_archived_decision, self._summary_state, self.delta_counts,
            self.signal_events, self.classes, self._paused_logged, self.signals, self.exec_block, self._screen_logged)
        self.history_pruned += prune_expired_mc(self._mc_cache, now)
        live = {t for t, m in self.markets.items() if m.close_ts and m.close_ts > now}
        await self.ws.set_markets(live)
        self.discovery_info = {"ts": now, "events": info, "markets": len(self.markets), "live_markets": len(live),
                               "unverified_rules": sum(1 for m in self.markets.values() if not m.rule.verified),
                               "failed_series": sorted(failed_series)}
        return failed

    def _market_row(self, m: Market, first: bool = False) -> dict:
        row = {"ticker": m.ticker, "event_ticker": m.event_ticker, "series_ticker": m.series_ticker,
               "asset": m.asset.value, "strike_type": m.strike_type,
               "floor_strike": None if m.floor_strike is None else str(m.floor_strike),
               "cap_strike": None if m.cap_strike is None else str(m.cap_strike),
               "open_time": m.open_time.isoformat() if m.open_time else None,
               "close_time": m.close_time.isoformat() if m.close_time else None,
               "rules_primary": m.rules_primary, "rule_verified": m.rule.verified,
               "benchmark_index": m.rule.benchmark_index, "status": m.status, "result": m.result,
               "expiration_value": m.expiration_value, "updated_ts_ms": _ms(), "raw": m.raw}
        row["first_seen_ts_ms"] = _ms() if first else None
        return row

    # ------------------------------------------------------------------ websocket handling
    async def _on_ws(self, f: dict) -> None:
        typ = f.get("type")
        msg = f.get("msg") or {}
        recv = _ms()
        if typ == "orderbook_snapshot":
            t = msg.get("market_ticker")
            b = self.books.get(t)
            if b is None:
                return
            b.apply_snapshot(msg.get("yes_dollars_fp") or [], msg.get("no_dollars_fp") or [], msg.get("clock"))
            if not b.yes and not b.no and t in self.markets and self.markets[t].close_ts and \
                    self.markets[t].close_ts <= time.time() + 5:
                b.closed = True
            self.netter.discard(t)   # the exchange snapshot supersedes pending netted deltas
            if t in self.focus:   # full-depth archive only for the focus set (storage policy)
                self.archiver.put("book_snapshots", {"ticker": t, "source": "ws_snapshot", "sid": f.get("sid"),
                                                     "seq": f.get("seq"), "clock": msg.get("clock"),
                                                     "yes": msg.get("yes_dollars_fp") or [],
                                                     "no": msg.get("no_dollars_fp") or [], "recv_ts_ms": recv})
        elif typ == "orderbook_delta":
            t = msg.get("market_ticker")
            if f.get("_gap"):
                self.netter.discard()
                for b in self.books.values():
                    b.invalidate()
                self._feed_event("kalshi_ws", "seq_gap", f"sid={f.get('sid')} seq={f.get('seq')}")
                return
            b = self.books.get(t)
            if b is None or not b.synced:
                return
            b.apply_delta(msg.get("side"), msg.get("price_dollars"), msg.get("delta_fp"), msg.get("clock"))
            self.flow.on_delta(t)
            self.delta_counts[t] = self.delta_counts.get(t, 0) + 1
            if t in self.focus and self.archive_deltas:
                for row in self.netter.add(t, f.get("sid"), f.get("seq"), msg.get("clock"), msg.get("side"),
                                           msg.get("price_dollars"), msg.get("delta_fp"), msg.get("ts_ms"), recv):
                    self.archiver.put("book_deltas", row)
        elif typ == "trade":
            t = msg.get("market_ticker")
            yp = msg.get("yes_price_dollars")
            side = msg.get("taker_outcome_side") or msg.get("taker_side")
            self.flow.on_trade(t, float(D(yp)), float(D(msg.get("count_fp"))), side)
            self.trades_hist[t].append((msg.get("ts_ms") or recv, yp, msg.get("count_fp"), side))
            self.archiver.put("trades", {"trade_id": msg.get("trade_id"), "ticker": t, "yes_price": yp,
                                         "no_price": msg.get("no_price_dollars"), "count": msg.get("count_fp"),
                                         "taker_side": side, "exch_ts_ms": msg.get("ts_ms"), "recv_ts_ms": recv})
        elif typ == "ticker":
            m = self.markets.get(msg.get("market_ticker"))
            if m is not None:
                if msg.get("yes_bid_dollars") is not None:
                    m.yes_bid = D(msg["yes_bid_dollars"])
                if msg.get("yes_ask_dollars") is not None:
                    m.yes_ask = D(msg["yes_ask_dollars"])
                if msg.get("price_dollars") is not None:
                    m.last_price = D(msg["price_dollars"])
                if msg.get("volume_fp") is not None:
                    m.volume = D(msg["volume_fp"])
        elif typ == "cfbenchmarks_value":
            tick = self.bench.ingest_ws(f)
            if tick:
                self.archiver.put("benchmark_ticks", {"index_id": tick.index_id, "source_ts_ms": tick.source_ts_ms,
                                                      "value": tick.value, "avg60": tick.avg60,
                                                      "avg60_window": tick.avg60_window,
                                                      "sending_ts_ms": tick.sending_ts_ms,
                                                      "recv_ts_ms": tick.recv_ts_ms})
        elif typ == "market_lifecycle_v2":
            t = msg.get("market_ticker")
            if t in self.markets:
                ev = msg.get("event_type")
                self.archiver.put("audit_log", {"ts_ms": recv, "kind": "market_lifecycle",
                                                "data": {"ticker": t, "event_type": ev, "msg": msg}})
                if ev in ("determined", "settled"):
                    asyncio.create_task(self._check_settlement(t))
                elif ev in ("deactivated", "close_date_updated", "metadata_updated"):
                    asyncio.create_task(self._refresh_market(t))
            elif msg.get("event_type") == "created":
                series = ((msg.get("additional_metadata") or {}).get("event_ticker") or "").split("-")[0]
                if any(series in sl for sl in HOURLY_SERIES.values()):
                    self.request_discovery()   # rollover: new hourly contract listed (coalesced, single flight)

    async def _refresh_market(self, t: str) -> None:
        try:
            m = self.markets.get(t)
            if m is None:
                return
            self.markets[t] = market_from_api(await self.rest.get_market(t), m.asset, m.series_ticker)
            self.archiver.put("markets", self._market_row(self.markets[t]))
        except Exception as e:  # noqa: BLE001
            self.errors.appendleft({"ts": time.time(), "error": f"refresh {t}: {e!r}"[:300]})

    # ------------------------------------------------------------------ REST fallback for books (no WS)
    async def _rest_book_fallback_loop(self) -> None:
        """Without an authenticated WS, poll REST order books for the near-the-money markets of the nearest
        expiry (public endpoint). Books are marked as REST snapshots; signals remain gated by the benchmark."""
        while True:
            await asyncio.sleep(10)
            if self.ws.connected:
                continue
            now = time.time()
            targets: list[str] = []
            for asset in Asset:
                ms = [m for m in self.markets.values() if m.asset is asset and m.close_ts and m.close_ts > now]
                if not ms:
                    continue
                nearest = min(m.close_ts for m in ms)
                cand = [m for m in ms if m.close_ts == nearest and m.yes_ask > 0 and m.yes_bid < 1]
                cand.sort(key=lambda m: abs(float(m.yes_bid + m.yes_ask) / 2 - 0.5))
                targets += [m.ticker for m in cand[:6]]
            for t in targets:
                try:
                    ob = (await self.rest.get_orderbook(t)).get("orderbook_fp") or {}
                    b = self.books.setdefault(t, OrderBook(t))
                    b.apply_snapshot(ob.get("yes_dollars") or [], ob.get("no_dollars") or [])
                    self.archiver.put("book_snapshots", {"ticker": t, "source": "rest", "sid": None, "seq": None,
                                                         "clock": None, "yes": ob.get("yes_dollars") or [],
                                                         "no": ob.get("no_dollars") or [], "recv_ts_ms": _ms()})
                except Exception as e:  # noqa: BLE001
                    self.errors.appendleft({"ts": time.time(), "error": f"rest book {t}: {e!r}"[:200]})

    @staticmethod
    def _load_shadow_cfg() -> dict | None:
        p = PROJECT_ROOT / "config" / "shadow_models.json"
        if not p.exists():
            return None
        try:
            cfg = json.loads(p.read_text())
            return cfg if cfg.get("mode") == "shadow" else None
        except Exception:  # noqa: BLE001
            return None

    def shadow_probability(self, m: Market, book) -> dict | None:
        """Experimental A-2.x probability for logging only: validated-vol LN probability, shrunk toward the market
        mid with the out-of-sample stacking coefficients. Never reaches decide() or the paper engine."""
        cfg = (self.shadow_cfg or {}).get("assets", {}).get(m.asset.value)
        var = self.shadow_var_1m.get(m.asset)
        if not cfg or var is None or book is None or book.mid() is None or not m.supported_strike or not m.close_ts:
            return None
        ws, _ = self._window_state(m.asset, m.close_ts, time.time())
        if ws is None:
            return None
        from .strategies.digital import prob_condition_ln
        sigma = math.sqrt(var / 60.0)
        p_raw = prob_condition_ln(ws, sigma, m.strike_type, None if m.floor_strike is None else float(m.floor_strike),
                                  None if m.cap_strike is None else float(m.cap_strike))
        a, b, c = cfg["stack"]
        mid = min(max(float(book.mid()), 1e-4), 1 - 1e-4)
        pr = min(max(p_raw, 1e-4), 1 - 1e-4)
        lm, lp = math.log(mid / (1 - mid)), math.log(pr / (1 - pr))
        p_stack = 1 / (1 + math.exp(-(a + b * lm + c * (lp - lm))))
        return {"p_raw": p_raw, "p_shadow": p_stack, "sigma_per_sqrt_s": sigma, "mid": mid}

    def apply_collection_level(self) -> int:
        """Translate the guard's persisted collection level into what this process records."""
        lvl = self.guard.level
        full_k, full_net = self.s.kqt_focus_per_event, self.s.kqt_archive_delta_net_ms
        k = {0: full_k, 1: min(3, full_k), 2: min(3, full_k), 3: 0}[lvl]
        net = {0: full_net, 1: max(5000, full_net), 2: max(5000, full_net), 3: max(5000, full_net)}[lvl]
        if net != self.netter.window_ms:
            for row in self.netter.flush():           # never lose pending rows when the window changes
                self.archiver.put("book_deltas", row)
            self.netter.window_ms = net
        self.focus_k = k
        self.archive_deltas = lvl <= 1
        self.archive_notrade = lvl <= 2
        return lvl

    def compute_focus(self, now: float | None = None) -> set[str]:
        """Full-depth recording set: per event, the K two-sided markets nearest the money (mid in [0.03, 0.97]),
        plus every market with an open paper position. Everything else gets compact summaries only."""
        now = now or time.time()
        k = self.focus_k
        by_event: dict[str, list[tuple[float, str]]] = defaultdict(list)
        for t, m in self.markets.items():
            if not m.close_ts or m.close_ts <= now:
                continue
            b = self.books.get(t)
            if b is None or not b.synced:
                continue
            mid = b.mid()
            if mid is None or not (Decimal("0.03") <= mid <= Decimal("0.97")):
                continue
            by_event[m.event_ticker].append((abs(float(mid) - 0.5), t))
        focus = {t for cands in by_event.values() for _, t in sorted(cands)[:k]}
        return focus | self.paper.open_tickers()

    def _snapshot_book(self, t: str, b: OrderBook, source: str) -> None:
        for row in self.netter.flush(t):          # pending netted deltas precede the anchor
            self.archiver.put("book_deltas", row)
        self.archiver.put("book_snapshots", {
            "ticker": t, "source": source, "sid": self.ws.sids.get("orderbook_delta"), "seq": None, "clock": b.clock,
            "yes": [[str(p), str(q)] for p, q in sorted(b.yes.items())],
            "no": [[str(p), str(q)] for p, q in sorted(b.no.items())], "recv_ts_ms": _ms()})

    async def _snapshot_loop(self) -> None:
        """Every 60 s: refresh the focus set (new members get an anchor snapshot so deltas are replayable),
        write compact market summaries; every 5 min: periodic anchors for changed focus books."""
        last_anchor: dict[str, int | None] = {}
        tick = 0
        while True:
            await asyncio.sleep(60)
            tick += 1
            new_focus = self.compute_focus()
            for t in self.focus - new_focus:
                b = self.books.get(t)
                if b is not None:
                    self._snapshot_book(t, b, "focus_exit")    # end-of-coverage marker for replay
                    last_anchor.pop(t, None)
            for t in new_focus - self.focus:
                b = self.books.get(t)
                if b is not None and b.synced:
                    self._snapshot_book(t, b, "focus_enter")   # anchor taken BEFORE deltas are archived
                    last_anchor[t] = b.clock
            self.focus = new_focus
            if tick % 5 == 0 and self.ws.connected:
                for t in self.focus:
                    b = self.books.get(t)
                    if b is not None and b.synced and last_anchor.get(t, -1) != b.clock:
                        last_anchor[t] = b.clock
                        self._snapshot_book(t, b, "periodic")
            self._write_summaries(force_heartbeat=(tick % 5 == 0))

    def _write_summaries(self, force_heartbeat: bool = False) -> None:
        now = _ms()
        if self.shadow_cfg:
            for t in self.focus:
                m = self.markets.get(t)
                sp = self.shadow_probability(m, self.books.get(t)) if m else None
                if sp:
                    d = self.decisions.get(t)
                    self.archiver.put("strategy_outputs", {
                        "ts_ms": now, "ticker": t, "strategy": "A2_shadow", "version": self.shadow_cfg.get("version", "?"),
                        "prob_yes": sp["p_shadow"], "uncertainty": None, "validated": False,
                        "data": {**sp, "champion_prob": None if d is None else d.prob_yes, "mode": "shadow (no orders)"}})
        for t, b in list(self.books.items()):
            if not b.synced or b.spread() is None:
                continue
            d = self.decisions.get(t)
            m = self.markets.get(t)
            yb, ya = b.best_yes_bid(), b.best_yes_ask()
            prob = None if d is None or d.prob_yes is None else round(d.prob_yes, 4)
            key = (str(yb), str(ya), prob)
            if not force_heartbeat and self._summary_state.get(t) == key:
                continue
            self._summary_state[t] = key
            ybl, yal = b.bids("yes"), b.asks("yes")
            self.archiver.put("market_summaries", {
                "ts_ms": now, "ticker": t, "yes_bid": _s(yb), "yes_ask": _s(ya),
                "yes_bid_size": _s(ybl[0].size) if ybl else None, "yes_ask_size": _s(yal[0].size) if yal else None,
                "depth_yes": _s(b.depth("yes")), "depth_no": _s(b.depth("no")),
                "last_price": _s(m.last_price) if m else None, "volume": _s(m.volume) if m else None,
                "model_prob_yes": prob, "uncertainty": None if d is None or d.uncertainty is None else round(d.uncertainty, 4),
                "model_version": A_VERSION, "focus": t in self.focus})

    # ------------------------------------------------------------------ reference prices (Coinbase)
    async def _coinbase_loop(self) -> None:
        url = "wss://ws-feed.exchange.coinbase.com"
        last_arch: dict[Asset, float] = {}
        inv = {v: k for k, v in COINBASE_PRODUCTS.items()}
        backoff = 1
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, max_size=2 ** 22, ssl=ssl_context()) as ws:
                    await ws.send(json.dumps({"type": "subscribe", "product_ids": list(COINBASE_PRODUCTS.values()),
                                              "channels": ["ticker"]}))
                    self._health("coinbase_ref", True, "connected")
                    backoff = 1
                    async for raw in ws:
                        m = json.loads(raw)
                        if m.get("type") != "ticker":
                            continue
                        a = inv.get(m.get("product_id"))
                        if a is None:
                            continue
                        ts = _iso_ts(m["time"]) if m.get("time") else time.time()
                        tick = RefTick("coinbase", m["product_id"], int(ts * 1000), float(m["price"]), _ms())
                        self.ref.add(a, tick, float(m.get("last_size") or 0))
                        if time.time() - last_arch.get(a, 0) >= 1.0:
                            last_arch[a] = time.time()
                            self.archiver.put("reference_ticks", {"source": "coinbase", "asset": a.value,
                                                                  "symbol": tick.symbol, "price": tick.price,
                                                                  "source_ts_ms": tick.ts_ms,
                                                                  "recv_ts_ms": tick.recv_ts_ms})
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self._health("coinbase_ref", False, repr(e)[:160])
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _fetch_ref_candles(self, asset: Asset) -> None:
        """Coinbase 1m candles (≈25h) — used ONLY as a volatility warm start, labelled 'reference'."""
        prod = COINBASE_PRODUCTS[asset]
        end = int(time.time())
        rows = {}
        for i in range(5):
            e = end - i * 300 * 60
            s = e - 300 * 60
            r = await self.http.get(f"https://api.exchange.coinbase.com/products/{prod}/candles",
                                    params={"granularity": 60, "start": s, "end": e})
            if r.status_code != 200:
                break
            for c in r.json():
                rows[int(c[0]) // 60] = float(c[4])
            await asyncio.sleep(0.2)
        if rows:
            mins = np.array(sorted(rows), dtype=np.int64)
            self.ref_minutes[asset] = (mins, np.array([rows[m] for m in mins]))

    # ------------------------------------------------------------------ volatility
    async def _vol_loop(self) -> None:
        last_ref = 0.0
        while True:
            if time.time() - last_ref > 1800:
                for a in Asset:
                    try:
                        await self._fetch_ref_candles(a)
                    except Exception as e:  # noqa: BLE001
                        self.errors.appendleft({"ts": time.time(), "error": f"candles {a}: {e!r}"[:200]})
                last_ref = time.time()
            for a in Asset:
                try:
                    self.vol[a] = await asyncio.to_thread(self._estimate_vol, a)
                except Exception as e:  # noqa: BLE001
                    self.errors.appendleft({"ts": time.time(), "error": f"vol {a}: {e!r}"[:200]})
            await asyncio.sleep(60)

    def _estimate_vol(self, a: Asset) -> V.VolEstimate:
        ser = self.bench.for_asset(a)
        ticks = list(ser.ticks)
        om, oc = V.minute_closes(np.array([t.source_ts_ms for t in ticks], dtype=np.int64),
                                 np.array([t.value for t in ticks])) if ticks else (np.array([]), np.array([]))
        rm, rc = self.ref_minutes.get(a, (np.array([], dtype=np.int64), np.array([])))
        # official minutes replace reference minutes where both exist
        merged = {int(m): c for m, c in zip(rm, rc)}
        for m, c in zip(om, oc):
            merged[int(m)] = float(c)
        if not merged:
            return V.estimate(np.array([]), np.array([]), 0, "none")
        mins = np.array(sorted(merged), dtype=np.int64)
        closes = np.array([merged[m] for m in mins])
        rmins, rets = V.log_returns(mins, closes)
        src = "official" if len(rm) == 0 else ("reference" if len(om) == 0 else "mixed")
        hour = time.gmtime().tm_hour
        est = V.estimate(rmins, rets, hour, src)
        sig_min = est.best() * math.sqrt(60) if est.best() else None
        feats = momentum.features_from_minutes(mins, closes, sig_min)
        self.momentum[a] = feats
        # shadow-model input: realized variance of 1-minute OFFICIAL returns over the last 60 minutes (per minute)
        if len(om) > 61:
            r = np.diff(np.log(oc[-61:]))
            if np.all(np.diff(om[-61:]) == 1):
                self.shadow_var_1m[a] = float(np.mean(r ** 2))
        self.archiver.put("features", {"asset": a.value, "ts_ms": _ms(),
                                       "data": {"vol": est.to_public(), "momentum": feats,
                                                "implied": self.implied.get(a.value)}})
        return est

    async def _implied_loop(self) -> None:
        while True:
            for cur, asset in (("BTC", "BTC"), ("ETH", "ETH")):
                d = await mispricing.fetch_dvol(self.http, cur)
                if d:
                    self.implied[asset] = d
            await asyncio.sleep(300)

    # ------------------------------------------------------------------ signals & decisions
    async def _signals_loop(self) -> None:
        while True:
            t0 = time.perf_counter()
            try:
                await self.run_signals()
            except Exception as e:  # noqa: BLE001
                log.exception("signal cycle failed")
                self.errors.appendleft({"ts": time.time(), "error": f"signals: {e!r}"[:300]})
            self.signal_cycle_ms = (time.perf_counter() - t0) * 1000
            await asyncio.sleep(1.0)

    def _window_state(self, a: Asset, close_ts: float, now: float) -> tuple[WindowState | None, float | None]:
        ser = self.bench.for_asset(a)
        last = ser.last
        if last is None:
            return None, None
        age = ser.staleness_s(now)
        obs_sum, obs_n = ser.settlement_window_partial(int(close_ts * 1000), int(now * 1000))
        return WindowState(last.value, int(now * 1000), int(close_ts * 1000), obs_sum, obs_n), age

    def _mc(self, a: Asset, close_ts: float, ws: WindowState, sigma: float, nu: float) -> np.ndarray:
        key = (a, close_ts)
        hit = self._mc_cache.get(key)
        if hit and time.time() - hit[0] < 2.0:
            return hit[1]
        avgs = simulate_average_t(ws, sigma, nu=nu, n_paths=20000)
        self._mc_cache[key] = (time.time(), avgs)
        return avgs

    def _ws_books_ok(self) -> bool:
        if self.ws.connected:
            return True
        return False

    async def run_signals(self) -> None:
        now = time.time()
        if self.netter._window_start is not None and now * 1000 >= self.netter._window_start + 2 * self.netter.window_ms:
            for row in self.netter.flush():       # quiet stream: don't hold a stale window
                self.archiver.put("book_deltas", row)
        exposure = self.paper.exposure()
        opps: list[Decision] = []          # execution TRADEs (may become paper orders)
        sig_opps: list[Decision] = []      # analysis TRADEs (alerts / ranking / hypothetical records)
        groups: dict[tuple[Asset, float], list[Market]] = defaultdict(list)
        for m in self.markets.values():
            if m.close_ts and m.close_ts > now:
                groups[(m.asset, m.close_ts)].append(m)
        upcoming = self.calendar
        for (a, close_ts), mkts in groups.items():
            ws, bench_age = self._window_state(a, close_ts, now)
            est = self.vol.get(a)
            news_risk = self.news.risk_for(a, upcoming=upcoming)
            samples = None
            if ws is not None and est is not None and est.best():
                sig = est.best() * est.tod_factor
                samples = await asyncio.to_thread(self._mc, a, close_ts, ws, sig, est.garch_nu or 4.0)
            for m in mkts:
                prob = unc = None
                expl = ""
                book = self.books.get(m.ticker)
                # Performance: a synced book without a two-sided market is blocked by the decision engine regardless
                # of the model ("one-sided/empty book"), so skip pricing it. ~95% of listed strikes are like this.
                empty_book = book is not None and book.synced and book.spread() is None
                if ws is not None and est is not None and est.best() and m.supported_strike and not empty_book:
                    try:
                        r = price_contract(ws, m.strike_type,
                                           None if m.floor_strike is None else float(m.floor_strike),
                                           None if m.cap_strike is None else float(m.cap_strike),
                                           sigma_ewma=est.ewma, sigma_garch=est.garch_for_horizon(ws.secs_to_close),
                                           sigma_realized=est.realized,
                                           tod=est.tod_factor, se_rel=est.se_rel, t_samples=samples)
                        prob, unc, expl = r.prob_yes, r.uncertainty, r.explanation
                        self.model_outputs[m.ticker] = {"strategy": "A_digital", "version": A_VERSION,
                                                        "prob_yes": prob, "uncertainty": unc, "members": r.members,
                                                        "sigma_per_sqrt_s": r.sigma_used, "explanation": expl,
                                                        "validated": False, "ts": now,
                                                        "window": {"s0": ws.s0, "obs_count": ws.obs_count,
                                                                   "obs_sum": ws.obs_sum,
                                                                   "secs_to_close": ws.secs_to_close}}
                    except Exception as e:  # noqa: BLE001
                        expl = f"model error: {e!r}"
                if not self._ws_books_ok() and book is not None:
                    # REST-polled books are acceptable for display; staleness enforced through book age
                    if book.age_s() is not None and book.age_s() > self.params.max_book_age_s:
                        book.invalidate()
                common = dict(fees=self.fee_for_series(m.series_ticker), params=self.params, benchmark_age_s=bench_age,
                              news_risk=news_risk, now_s=now,
                              model_explanation=expl or "No model forecast (missing benchmark or volatility).")
                # A. EXECUTION permission: real risk manager + real exposure (unchanged; authorizes paper orders)
                d = decide(m, book, prob, unc, risk=self.risk, exposure=exposure, **common)
                # B. ANALYSIS: identical market/data/model/fee gates, but independent of the paper account's state
                acct = [r for r in d.reasons if is_account_state_reason(r)]
                sig = d if (d.action == "TRADE" or not acct) else \
                    decide(m, book, prob, unc, risk=self.analysis_risk, exposure=Exposure(), **common)
                prev = self.signals.get(m.ticker)
                self.decisions[m.ticker] = d
                self.signals[m.ticker] = sig
                if acct:
                    self.exec_block[m.ticker] = acct
                else:
                    self.exec_block.pop(m.ticker, None)
                if prev is None or (prev.action, prev.side) != (sig.action, sig.side):
                    self.signal_events[m.ticker].append((int(now), sig.action, sig.side, sig.cons_ev_per_contract))
                self.classes[m.ticker] = self._classify(sig, book)
                self.classes[m.ticker]["execution"] = self._exec_status(d, acct)
                if sig.action == "TRADE":
                    sig_opps.append(sig)
                if book is not None and book.synced:
                    hist_append(self.price_hist[m.ticker], (int(now), _f(book.best_yes_bid()), _f(book.best_yes_ask()),
                                                            prob, book.imbalance()))
                self._archive_decision(d, prob, unc)
                if d.action == "TRADE":
                    opps.append(d)
                await self._signal_change(prev, d)
        opps.sort(key=lambda d: d.rank_score, reverse=True)
        self.opportunities = opps
        # notifications + paper trading
        live_classes = {t: self.classes[t] for t in self.classes if t in self.markets
                        and self.markets[t].close_ts and self.markets[t].close_ts > now}
        mark_related(live_classes, {t: self.markets[t].event_ticker for t in live_classes})
        await self._run_alerts(live_classes, now)
        # A-1.1 paper control (unvalidated). Auto entries can be paused in Settings; while paused, the would-be
        # entries are still recorded (strategy_outputs, once per contract/side/hour) for research comparison.
        auto = self.s.kqt_paper_auto_trade and self.store.data["paper"].get("auto_trade", True)
        executed = set()
        if auto:
            for d in opps[:10]:                          # ONLY execution-permitted decisions reach the paper engine
                await self.paper.submit(d, self.markets[d.ticker], self.books.get)
                executed.add(d.ticker)
        # would-have-traded record for every analysis signal that was not executed (paused or blocked)
        sig_opps.sort(key=lambda d: d.rank_score, reverse=True)
        for sd in sig_opps[:25]:
            if sd.ticker in executed:
                continue
            why = "auto entries paused (Settings)" if not auto else \
                ("; ".join(self.exec_block.get(sd.ticker, [])) or "not among the top-10 executed decisions")
            key = f"{sd.side}:{int(now // 3600)}"
            if self._paused_logged.get(sd.ticker) != key:
                self._paused_logged[sd.ticker] = key
                self.paused_entries += 1
                self.archiver.put("strategy_outputs", {
                    "ts_ms": sd.ts_ms, "ticker": sd.ticker, "strategy": "A1.1_unexecuted_signal", "version": A_VERSION,
                    "prob_yes": sd.prob_yes, "uncertainty": sd.uncertainty, "validated": False,
                    "data": {"side": sd.side, "qty": sd.qty, "entry_price": sd.entry_price, "avg_price": sd.avg_price,
                             "cons_ev_per_contract": sd.cons_ev_per_contract, "secs_to_close": sd.secs_to_close,
                             "not_executed_because": why, "note": "hypothetical signal recorded for research only"}})
        # cross-strike (every ~5s)
        if int(now) % 5 == 0:
            outs: list[StrategyOutput] = []
            by_event: dict[str, list[Market]] = defaultdict(list)
            for m in self.markets.values():
                if m.close_ts and m.close_ts > now:
                    by_event[m.event_ticker].append(m)
            for ev, ms in by_event.items():
                outs += cross_strike.check_event(ms, self.books, self.fee_for_series(ms[0].series_ticker))
            self.cross_outputs = outs
            for o in outs:
                if o.features.get("type") in ("vertical", "range_basket") and o.constraint.get("arbitrage", True) \
                        and float(o.features.get("locked_edge", 0)) > 0:
                    self.archiver.put("strategy_outputs", {"ts_ms": _ms(), "ticker": o.ticker, "strategy": o.strategy,
                                                           "version": o.version, "prob_yes": None, "uncertainty": None,
                                                           "validated": False, "data": o.to_public()})
        await self._broadcast()

    def _archive_decision(self, d: Decision, prob, unc) -> None:
        last = self._last_archived_decision.get(d.ticker)
        now = time.time()
        state = (d.action, d.side, d.reasons[0].split(":")[0] if d.reasons else "")
        if last and last[0] == state:
            # unchanged state: TRADE re-archived every 5 s, NO_TRADE every 5 min (storage budget)
            if now - last[1] < (5 if d.action == "TRADE" else 300):
                return
        if d.action != "TRADE" and not self.archive_notrade:
            return                      # SAFE_DEGRADED: only TRADE decisions (essential) are written
        if d.action != "TRADE" and d.ticker not in self.focus and last is not None:
            # Storage policy: non-focus NO_TRADE state changes are covered by market_summaries (prob + quote);
            # only the first decision per market is archived for provenance.
            return
        self._last_archived_decision[d.ticker] = (state, now)
        self.archiver.put("decisions", {"id": d.id, "ts_ms": d.ts_ms, "ticker": d.ticker, "asset": d.asset,
                                        "action": d.action, "side": d.side, "qty": d.qty,
                                        "entry_price": d.entry_price,
                                        "conservative_ev_per_contract": d.cons_ev_per_contract,
                                        "reasons": d.reasons,
                                        # full evaluation JSON only for TRADE decisions (the audit-relevant ones)
                                        "data": d.to_public() if d.action == "TRADE" else
                                        {"prob_yes": d.prob_yes, "uncertainty": d.uncertainty,
                                         "secs_to_close": d.secs_to_close, "model_version": A_VERSION}})
        if prob is not None and (d.action == "TRADE" or d.ticker in self.focus):
            mo = self.model_outputs.get(d.ticker, {})
            self.archiver.put("strategy_outputs", {"ts_ms": d.ts_ms, "ticker": d.ticker, "strategy": "A_digital",
                                                   "version": A_VERSION, "prob_yes": prob, "uncertainty": unc,
                                                   "validated": False, "data": {"members": mo.get("members"),
                                                                                "window": mo.get("window"),
                                                                                "sigma": mo.get("sigma_per_sqrt_s")}})

    async def _signal_change(self, prev: Decision | None, d: Decision) -> None:
        if prev is None or prev.action != "TRADE":
            return
        if d.action == "NO_TRADE" or d.side != prev.side:
            await self.notifier.send(Notification(
                "signal_change", f"Signal withdrawn: {d.ticker}",
                f"Previous {prev.side.upper()} opportunity no longer qualifies: {'; '.join(d.reasons[:3]) or 'edge gone'}",
                dedupe_key=f"chg:{d.ticker}:{prev.side}", expires_ms=d.ts_ms + int(max(d.secs_to_close, 0) * 1000)),
                ttl_s=300)

    # ------------------------------------------------------------------ classification + alerts
    def _classify(self, d: Decision, book) -> dict:
        mid = spread = age = None
        if book is not None and book.synced and book.spread() is not None:
            mid, spread, age = float(book.mid()), float(book.spread()), book.age_s()
        p = d.prob_yes
        interesting = d.action == "TRADE" or (p is not None and mid is not None and abs(p - mid) >= 0.04)
        if not interesting:
            return {"tier": "NO_TRADE", "label": "NO TRADE", "market_mid": mid, "model_minus_market":
                    None if p is None or mid is None else p - mid, "why": "; ".join(d.reasons[:3]) or "no executable edge",
                    "cautions": [], "caution_text": [], "validated": False, "strategy": "A_digital", "version": A_VERSION}
        lite = {"action": d.action, "side": d.side, "prob_yes": p, "reasons": d.reasons, "asset": d.asset,
                "secs_to_close": d.secs_to_close, "entry_price": d.entry_price,
                "cons_ev_per_contract": d.cons_ev_per_contract,
                "yes": {"avg_price": d.yes.avg_price} if d.yes else None,
                "no": {"avg_price": d.no.avg_price} if d.no else None}
        return classify(lite, mid=mid, spread=spread, book_age_s=age, validated=self.validated,
                        strategy="A_digital", version=A_VERSION, watch_gap=0.05)

    def _exec_status(self, d: Decision, acct: list[str]) -> dict:
        """Paper-EXECUTION permission for this contract — reported separately from the analysis signal."""
        auto = self.s.kqt_paper_auto_trade and self.store.data["paper"].get("auto_trade", True)
        if d.action == "TRADE":
            return {"permitted": auto, "blocked_by": [] if auto else ["automatic paper entries paused (Settings)"]}
        return {"permitted": False, "blocked_by": acct}

    def paper_status_text(self, cls: dict | None = None) -> str:
        auto = self.s.kqt_paper_auto_trade and self.store.data["paper"].get("auto_trade", True)
        blk = self._paper_block_reason()
        if blk:
            head = f"Blocked — {blk}"
        elif not auto:
            head = "Paused — automatic paper entries paused in Settings"
        else:
            ex = (cls or {}).get("execution") or {}
            head = "Active — paper entries allowed" if ex.get("permitted", True) else \
                "Blocked for this contract — " + "; ".join(ex.get("blocked_by") or ["engine gates"])
        return head + ". Analysis and notifications remain active."

    def kalshi_url(self, m) -> str | None:
        meta = self.series_meta.get(m.series_ticker) or {}
        return kalshi_event_url(m.series_ticker, m.event_ticker, meta.get("title"))

    def signal_detail(self, t: str, now: float | None = None) -> dict | None:
        """Everything an alert / /why / /top needs for one contract, from the ANALYSIS decision."""
        now = now or time.time()
        m, d, b, r = self.markets.get(t), self.signals.get(t), self.books.get(t), self.classes.get(t)
        if m is None or d is None or r is None:
            return None
        side = r.get("side")
        se = (d.yes if side == "yes" else d.no) if side else None
        f = lambda x: None if x in (None, "") else float(x)                       # noqa: E731
        qty = f(se.qty) if se else None
        fee_pc = (f(se.fees_total) / qty) if se and qty else (
            float(self.fee_for_series(m.series_ticker).trade_fee(Decimal(100), Decimal(se.best_ask))) / 100
            if se and se.best_ask else None)
        mo = self.model_outputs.get(t) or {}
        sig_dist = None
        try:
            s0, sg = mo.get("window", {}).get("s0"), mo.get("sigma_per_sqrt_s")
            k = f(m.floor_strike) if m.floor_strike is not None else f(m.cap_strike)
            if s0 and sg and k and d.secs_to_close > 0:
                sig_dist = math.log(s0 / k) / (sg * math.sqrt(d.secs_to_close))
        except (ValueError, ZeroDivisionError, TypeError):
            sig_dist = None
        price = f(se.best_ask) if se else r.get("side_price")
        spread = f(b.spread()) if b is not None and b.synced and b.spread() is not None else None
        depth = f(se.depth_at_ask) if se else None
        cons = f(se.cons_ev_per_contract) if se else None
        cond = self.conditions.get(m.asset.value) or {}
        nr = self.news.risk_for(m.asset, upcoming=self.calendar)
        executable = r["tier"] in ("EXPERIMENTAL", "VALIDATED")
        pressure = (cond.get("flow") or {}).get("pressure")
        flow_against = None if pressure is None or not side else ((pressure <= -0.5) if side == "yes" else (pressure >= 0.5))
        brief = self.research_brief.get(m.asset.value) or {}
        beta = brief.get("beta_fresh") or {}
        asset_evidence = bool(beta and beta.get("lo") is not None and beta["lo"] > 0)
        conf = assess_confidence(
            uncertainty=d.uncertainty, members=mo.get("members"), book_age_s=None if b is None else b.age_s(),
            bench_age_s=self.bench.for_asset(m.asset).staleness_s(now), spread=spread, depth=depth,
            qty=qty, cons_edge=cons, side_price=price, secs_to_close=d.secs_to_close, news_risk=nr,
            states=cond.get("states"), oos=self.research_brief.get(m.asset.value), flow_against=flow_against) if executable else \
            {"level": "N/A", "label": "N/A — research watchlist (not executable)", "criteria": [], "cap": None}
        pstatus = self.paper_status_text(r)
        expl = explain_signal(m=m, side=side or "yes", p_side=f(se.prob) if se else None, price=price,
                              break_even=f(se.break_even_prob) if se else None,
                              spot=(mo.get("window") or {}).get("s0"), sigma_dist=sig_dist, spread=spread, depth=depth,
                              uncertainty=d.uncertainty, confidence=conf, states=cond.get("states"), news_risk=nr,
                              tier=r["tier"], exec_status=pstatus)
        mid = r.get("market_mid")
        return {
            "ticker": t, "event": m.event_ticker, "series": m.series_ticker, "asset": m.asset.value,
            "title": contract_title(m), "tier": r["tier"], "side": side,
            "recommendation": ({"VALIDATED": "VALIDATED", "EXPERIMENTAL": "EXPERIMENTAL"}.get(r["tier"], "") +
                               f" {side.upper()} CANDIDATE").strip() if executable and side else
            ("RESEARCH WATCHLIST — NOT EXECUTABLE" if r["tier"] == "WATCHLIST" else "NO TRADE"),
            "kalshi_url": self.kalshi_url(m), "kalshi_url_note": VERIFIED_NOTE,
            "close_ts": m.close_ts, "secs_to_close": d.secs_to_close,
            "price": price, "best_ask": f(se.best_ask) if se else None, "depth": depth, "spread": spread,
            "fee_per_contract": fee_pc, "slippage": (f(se.avg_price) - f(se.best_ask)) if se and se.avg_price and se.best_ask else None,
            "limit_price": se.worst_price if se and executable else None,
            "break_even": f(se.break_even_prob) if se else None, "p_win": f(se.prob) if se else None,
            "p_win_conservative": f(se.prob_conservative) if se else None,
            "market_p_side": None if mid is None else (mid if side == "yes" else 1 - mid),
            "ev_point": f(se.ev_per_contract) if se else None, "cons_ev": cons if executable else None,
            "return_on_risk": se.return_on_risk if se and executable else None,
            "qty": int(qty) if qty and executable else None, "max_loss": f(se.cash_out) if se and executable else None,
            "uncertainty": d.uncertainty, "confidence": conf, "explanation": expl, "paper_status": pstatus,
            "execution": r.get("execution"), "cautions": r.get("cautions", []), "caution_text": r.get("caution_text", []),
            "strategy": r.get("strategy"), "version": r.get("version"), "why": r.get("why"),
            "gap": r.get("model_minus_market"), "snapshot_ts": now,
            "model_p_side": None if d.prob_yes is None or not side else (d.prob_yes if side == "yes" else 1 - d.prob_yes),
            "track_record": self._track_record(m.asset.value) if executable else None,
            "book_age_s": None if b is None else b.age_s(),
            "news_risk": bool(nr and (nr.get("block") or nr.get("elevated"))),
            "states": cond.get("states"), "flow_against": flow_against, "asset_evidence": asset_evidence,
            "evidence": self._evidence_text(m.asset.value),
            "ev_reason": (f"Expected value is positive because the conservative win probability "
                          f"({(se.prob_conservative if se else 0)*100:.1f}%) exceeds the all-in break-even "
                          f"({(f(se.break_even_prob) or 0)*100:.1f}%) after Kalshi fees."
                          if executable and se and se.break_even_prob else None),
            "related": r.get("related", []),
        }

    def _evidence_text(self, asset: str) -> str:
        b = self.research_brief.get(asset) or {}
        beta = b.get("beta_fresh") or {}
        sel = (b.get("selection") or {}).get("realized_edge_ci") or {}
        parts = []
        if beta.get("point") is not None:
            parts.append(f"out-of-sample model weight vs Kalshi's price β={beta['point']:.2f} "
                         f"[{beta['lo']:.2f}, {beta['hi']:.2f}]"
                         + (" (information beyond the price)" if beta["lo"] > 0 else " (no demonstrated information beyond the price)"))
        if sel.get("point") is not None:
            parts.append(f"the Stage 2 raw selection rule realized {sel['point']*100:+.1f}¢ "
                         f"[{sel['lo']*100:+.1f}, {sel['hi']*100:+.1f}] per contract")
        parts.append("0 of 15 strategies passed the frozen validation criteria")
        return f"{asset}: " + "; ".join(parts) + "."

    def _track_record(self, asset: str) -> str:
        p = self.paper_by_asset().get(asset) or {}
        tot = self.paper.summary()
        return (f"A-1.1 is unvalidated; its paper record is {tot.get('settled_positions')} settled, realized "
                f"${float(tot.get('realized_pnl') or 0):,.2f} overall ({asset}: {p.get('settled', 0)} settled, "
                f"${p.get('realized_pnl', 0):,.2f}); Stage 2 backtests of the raw model lost money on 4/5 assets.")

    def _candidate(self, t: str, r: dict, now: float) -> dict | None:
        c = self.signal_detail(t, now)
        if c is None or c.get("market_p_side") is None or not c.get("side"):
            return None
        c["entry_price"] = c["limit_price"]
        c["side_price"] = c["price"]
        return c

    async def _run_alerts(self, live_classes: dict, now: float) -> None:
        t0 = time.perf_counter()
        cands = [c for t, r in live_classes.items() if r["tier"] in ("EXPERIMENTAL", "VALIDATED", "WATCHLIST")
                 for c in [self._candidate(t, r, now)] if c]
        st = self.store.data
        self._record_screening(cands, now)
        tracked = {k.split(":")[0] for k in self.alerts.state}
        reasons = {t: "; ".join((self.signals[t].reasons or ["engine no longer says TRADE"])[:2])
                   for t in tracked if t in self.signals}
        notes = self.alerts.evaluate(cands, st["notifications"], self.store.preset(), set(st["monitored_assets"]),
                                     st["dashboard_url"].rstrip("/"), now, engine_reason=reasons)
        for n in notes:
            await self.notifier.send(n, ttl_s=30)
        self.alert_cycle_ms = (time.perf_counter() - t0) * 1000

    def _record_screening(self, cands: list[dict], now: float) -> None:
        """Research record of EVERY screened candidate (sent or rejected, with the reason), once per contract/side/hour."""
        from .notify.alerts import disqualify_reason, rank_score
        st = self.store.data
        preset = self.store.preset()
        for c in cands:
            key = f"screen:{c.get('side')}:{int(now // 3600)}"
            if self._screen_logged.get(c["ticker"]) == key:
                continue
            self._screen_logged[c["ticker"]] = key
            why = disqualify_reason(c, preset, st["notifications"]["categories"], set(st["monitored_assets"]))
            self.archiver.put("strategy_outputs", {
                "ts_ms": int(now * 1000), "ticker": c["ticker"], "strategy": "alert_screen", "version": A_VERSION,
                "prob_yes": None, "uncertainty": c.get("uncertainty"), "validated": False,
                "data": {"tier": c["tier"], "side": c.get("side"), "sensitivity": st["notifications"]["sensitivity"],
                         "qualified": why is None, "rejected_because": why, "rank_score": rank_score(c),
                         "confidence": (c.get("confidence") or {}).get("level"), "cons_ev": c.get("cons_ev"),
                         "price": c.get("price"), "spread": c.get("spread"), "secs_to_close": c.get("secs_to_close")}})

    def best_candidate(self, now: float | None = None) -> dict | None:
        """Strongest contract that passes ALL current alert filters right now (None if nothing qualifies)."""
        from .notify.alerts import disqualify_reason, rank_score
        now = now or time.time()
        st = self.store.data
        preset = self.store.preset()
        best = None
        for t, r in self.classes.items():
            if r.get("tier") not in ("EXPERIMENTAL", "VALIDATED"):
                continue
            m = self.markets.get(t)
            if m is None or not m.close_ts or m.close_ts <= now:
                continue
            c = self._candidate(t, r, now)
            if c is None or disqualify_reason(c, preset, st["notifications"]["categories"], set(st["monitored_assets"])):
                continue
            if best is None or rank_score(c) > rank_score(best):
                best = c
        return best

    def _route(self, n: Notification):
        cfg = self.store.data["notifications"]
        cat = KIND_CATEGORY.get(n.kind)
        if cat and not cfg["categories"].get(cat, True):
            return None, "category disabled"
        push = {c for c in ("telegram", "discord") if cfg["channels"].get(c)}
        if n.kind != "test":                       # push only selected categories (+ critical warnings if enabled)
            pc = cfg.get("telegram_categories") or {}
            if not (pc.get(cat or "", False) or (n.severity == "critical" and cfg.get("telegram_critical", True))):
                push = set()
        ch = {"inapp"} | push
        if n.kind != "test" and float(cfg.get("muted_until") or 0) > time.time() and n.severity != "critical":
            return {"inapp"}, "muted: in-app only"
        if n.kind != "test" and in_quiet_hours(cfg["quiet_hours"], datetime.now()) and not (
                n.severity == "critical" and cfg["quiet_hours"].get("allow_critical", True)):
            return {"inapp"}, "quiet hours: in-app only"
        return ch, None

    def apply_settings(self) -> None:
        """Apply settings that affect the running terminal.
        - daily_loss_usd: user-adjustable up OR down (1 … paper capital); sets the dollar amount AND the matching % of
          capital so the effective daily loss cap equals the chosen value. Empty → .env defaults.
        - per_position_usd / event_usd: tighten-only (clamped to the .env caps)."""
        pr = (self.store.data.get("paper_risk") or {})
        L = self.risk.limits
        for k, cap in self.risk_caps.items():
            v = pr.get(k)
            if k == "daily_loss_usd":
                if v not in (None, ""):
                    val = min(max(Decimal(str(v)), Decimal("1")), L.capital)
                    L.daily_loss_usd, L.daily_loss_pct = val, val / L.capital
                else:
                    L.daily_loss_usd, L.daily_loss_pct = cap, self.risk_default_daily_pct
            elif v not in (None, ""):
                setattr(L, k, min(Decimal(str(v)), cap))
            else:
                setattr(L, k, cap)

    # ------------------------------------------------------------------ nightly incremental quote backfill
    async def _nightly_backfill_loop(self) -> None:
        """Once a day at ~04:30 local: fetch the last 2 complete UTC days of Kalshi markets/candles and CF index data
        (resumable; completed parts are skipped) so quote history never ages out of Kalshi's historical window.
        Runs only while the storage guard allows backfills (L0/L1) and never overlaps another backfill."""
        while True:
            now = datetime.now()
            target = now.replace(hour=4, minute=30, second=0, microsecond=0)
            if target <= now:
                target = target.replace(day=now.day) + __import__("datetime").timedelta(days=1)
            await asyncio.sleep(max(60.0, (target - now).total_seconds()))
            await self.run_incremental_backfill()

    async def run_incremental_backfill(self) -> dict:
        import subprocess
        st = self.guard.last
        if st is not None and not st.backfill_allowed:
            res = {"skipped": f"storage guard: {st.state}"}
        elif self.nightly_backfill["running"] or subprocess.run(["pgrep", "-f", "scripts/backfill.py"],
                                                                capture_output=True).stdout.strip():
            res = {"skipped": "a backfill is already running"}
        else:
            self.nightly_backfill["running"] = True
            log_path = PROJECT_ROOT / "data" / "logs" / "backfill_nightly.log"
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(PROJECT_ROOT / "scripts" / "backfill.py"), "--days", "2",
                    cwd=str(PROJECT_ROOT), stdout=open(log_path, "ab"), stderr=asyncio.subprocess.STDOUT)
                rc = await proc.wait()
                res = {"exit_code": rc, "log": str(log_path)}
            finally:
                self.nightly_backfill["running"] = False
        self.nightly_backfill.update(last_run=time.time(), last_result=res)
        self.archiver.put("audit_log", {"ts_ms": _ms(), "kind": "nightly_backfill", "data": res})
        return res

    # ------------------------------------------------------------------ continuous market analysis
    async def _analysis_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                self._analyze(time.time())
            except Exception as e:  # noqa: BLE001
                self.errors.appendleft({"ts": time.time(), "error": f"analysis: {e!r}"[:200]})
            await asyncio.sleep(10)

    def _analyze(self, now: float) -> None:
        cfg = self.store.data["notifications"]
        minute_series = {}
        for a in Asset:
            ser = self.bench.for_asset(a)
            mts, mc = AN.minute_closes(ser.values_since(int((now - 8 * 3600) * 1000)))
            minute_series[a.value] = (mts, mc)
            pf = AN.price_features(mts, mc)
            live = [m for m in self.markets.values() if m.asset is a and m.close_ts and m.close_ts > now]
            rows, trades, strikes = [], [], []
            next_close = min((m.close_ts for m in live), default=None)
            for m in live:
                b = self.books.get(m.ticker)
                if b is not None and b.synced:
                    sp = b.spread()
                    rows.append({"spread": None if sp is None else float(sp),
                                 "mid": None if sp is None else float(b.mid()),
                                 "depth_yes": float(b.depth("yes")), "depth_no": float(b.depth("no")),
                                 "imbalance": b.imbalance()})
                trades += list(self.trades_hist.get(m.ticker, ()))
                if m.close_ts == next_close and m.floor_strike is not None and m.strike_type.startswith("greater"):
                    strikes.append(float(m.floor_strike))
            bf = AN.book_features(rows)
            ff = AN.flow_features(trades, now)
            est = self.vol.get(a)
            sig = est.best() * est.tod_factor if est and est.best() else None
            sd = AN.strike_distance(pf.get("price"), strikes, sig, None if next_close is None else next_close - now)
            nr = self.news.risk_for(a, upcoming=self.calendar)
            nxt = next((e for e in sorted(self.calendar, key=lambda e: e["ts_ms"]) if e["ts_ms"] / 1000 > now), None)
            next_event = None if nxt is None or nxt["ts_ms"] / 1000 - now > 24 * 3600 else \
                {"name": nxt["title"], "mins": int((nxt["ts_ms"] / 1000 - now) // 60)}
            states, obs = AN.classify_conditions(pf, bf, nr, next_event)
            self.conditions[a.value] = {"ts": now, "states": states, "observations": obs, "price": pf, "book": bf,
                                        "flow": ff, "strikes": sd, "next_event": next_event,
                                        "disclaimer": AN.NO_PREDICTION}
            # market-move alert: |5-min move| ≥ k·σ (σ from the longer-run 1-min realized vol)
            if pf.get("ret_5m") is not None and pf.get("vol_long_ann"):
                s1 = pf["vol_long_ann"] / AN.ANN
                z5 = pf["ret_5m"] / (s1 * math.sqrt(5)) if s1 > 0 else 0
                if abs(z5) >= float(cfg["market_move_sigma"]):
                    asyncio.ensure_future(self.notifier.send(Notification(
                        "market_move", f"{a.value} moved {pf['ret_5m']:+.2%} in 5 min ({z5:+.1f}σ)",
                        f"Official {BENCHMARK_INDEX[a]} now {pf['price']:,.4g}. Observation only — not a trade signal.\n"
                        f"Open: {self.store.data['dashboard_url']}/chart?asset={a.value}",
                        dedupe_key=f"move:{a.value}", severity="warn", data={"asset": a.value}), ttl_s=900))
            age = ser.staleness_s(now)
            if age is not None and age > 30 and live:
                asyncio.ensure_future(self.notifier.send(Notification(
                    "stale", f"Stale data: {BENCHMARK_INDEX[a]} {age:.0f}s old",
                    f"Official benchmark for {a.value} has not updated for {age:.0f}s; signals for {a.value} are "
                    "suppressed by the decision engine until it recovers.", dedupe_key=f"stale:{a.value}",
                    severity="warn"), ttl_s=600))
        self.cross_corr = AN.cross_asset_corr(minute_series, 120)

    # ------------------------------------------------------------------ settlement
    async def _settlement_loop(self) -> None:
        while True:
            now = time.time()
            events: dict[str, list[str]] = defaultdict(list)
            for t, m in list(self.markets.items()):
                if t in self._settled or not m.close_ts or m.close_ts > now - 5:
                    continue
                events[m.event_ticker].append(t)
            for ev, tickers in events.items():
                try:  # one request per event instead of one per market
                    raws = {r["ticker"]: r for r in await self.rest.get_markets(event_ticker=ev)}
                except Exception as e:  # noqa: BLE001
                    self.errors.appendleft({"ts": time.time(), "error": f"settlement {ev}: {e!r}"[:200]})
                    continue
                for t in tickers:
                    if t in raws:
                        await self._check_settlement(t, raws[t])
            await asyncio.sleep(15)

    async def _check_settlement(self, t: str, raw: dict | None = None) -> None:
        m = self.markets.get(t)
        if m is None or t in self._settled:
            return
        if raw is None:
            try:
                raw = await self.rest.get_market(t)
            except Exception:  # noqa: BLE001
                return
        nm = market_from_api(raw, m.asset, m.series_ticker)
        self.markets[t] = nm
        if nm.result not in ("yes", "no"):
            return
        self._settled.add(t)
        ser = self.bench.for_asset(m.asset)
        s, n = ser.settlement_window_partial(int(m.close_ts * 1000), int(m.close_ts * 1000))
        our = s / n if n else None
        self.archiver.put("settlements", {"ticker": t, "result": nm.result, "expiration_value": nm.expiration_value,
                                          "our_avg60_estimate": our, "recorded_ts_ms": _ms()})
        self.archiver.put("markets", self._market_row(nm))
        closed = self.paper.settle(t, nm.result)
        for p in closed:
            await self.notifier.send(Notification(
                "settlement", f"Settled {t}: {nm.result.upper()}",
                f"Paper {p.side.upper()} ×{p.qty}: payout {p.payout}, P&L {p.realized_pnl} (SIMULATED). "
                f"Kalshi expiration value {nm.expiration_value}; our 60s avg estimate {our}.",
                dedupe_key=f"settle:{t}:{p.side}"))
        if closed:
            self._check_daily_loss()

    def _check_daily_loss(self) -> None:
        lim = self.risk.limits.daily_loss_cap
        if -self.paper.realized_today() >= lim:
            self.risk.record_violation("daily_loss", f"realized today {self.paper.realized_today()} ≤ -{lim}")
            asyncio.ensure_future(self.notifier.send(Notification(
                "risk", "Daily loss limit reached", f"New paper entries blocked until {utc_reset_et()} (limit ${lim}).",
                dedupe_key=f"risk:daily:{time.strftime('%Y-%m-%d')}", severity="critical"), ttl_s=86400))

    # ------------------------------------------------------------------ news
    async def _news_loop(self) -> None:
        while True:
            try:
                new = await poll_feeds(self.http, self.news)
                ok = sum(1 for v in self.news.source_status.values() if v.get("ok"))
                self._health("news", ok > 0, f"{ok}/{len(self.news.source_status)} sources OK")
                for it in new:
                    self.archiver.put("news", {"id": it.id, "source": it.source, "title": it.title, "url": it.url,
                                               "published_ts_ms": it.published_ts_ms, "fetched_ts_ms": it.fetched_ts_ms,
                                               "assets": it.assets, "category": it.category,
                                               "significance": it.significance, "time_verified": it.time_verified,
                                               "summary": it.summary, "simhash": it.simhash})
                    fresh = it.time_verified and it.published_ts_ms and _ms() - it.published_ts_ms < 30 * 60_000
                    if fresh and it.significance >= 0.6:
                        await self.notifier.send(Notification(
                            "news", f"[{it.category}] {it.title[:120]}",
                            f"{it.source} · assets: {', '.join(it.assets) or '—'} · {it.url}",
                            dedupe_key=f"news:{it.id}", severity="warn" if it.significance >= 0.8 else "info"),
                            ttl_s=86400)
            except Exception as e:  # noqa: BLE001
                self._health("news", False, repr(e)[:160])
            self.calendar = load_calendar()
            await asyncio.sleep(90)

    # ------------------------------------------------------------------ storage policy
    async def _storage_loop(self) -> None:
        """Guard every 60 s; rotation every 5 min (worker thread); retention planning hourly."""
        self.guard.notifier = self.notifier
        await asyncio.to_thread(self.rotator.recover)
        tick = 0
        while True:
            try:
                st = await asyncio.to_thread(self.guard.evaluate)
                self.apply_collection_level()
                if tick % 5 == 0 and (self._rotate_proc is None or self._rotate_proc.returncode is not None):
                    # Separate low-priority process (same code + file lock) so heavy hours never stall the live loop.
                    self._rotate_proc = await asyncio.create_subprocess_exec(
                        "nice", "-n", "10", sys.executable, str(PROJECT_ROOT / "scripts" / "storage_rotate.py"),
                        "--max-hours", "6", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    self.rotation_runs += 1
                if tick % 60 == 0:
                    plan = await asyncio.to_thread(self.guard.create_plan)
                    if plan and plan["status"] == "pending":
                        if self.guard.policy.auto_delete_detail:
                            await asyncio.to_thread(self.guard.execute_plan, plan["plan_id"], False)
                        elif st.archive_bytes > self.guard.policy.target_gb * 1e9:
                            await self.notifier.send(Notification(
                                "risk", "Storage: deletion approval needed",
                                f"Archive is above the {self.guard.policy.target_gb} GB target. Retention plan "
                                f"{plan['plan_id']} would free {plan['bytes'] / 1e9:.2f} GB of detailed order-book data "
                                f"older than {self.guard.policy.detail_retention_hours} h (summaries kept). "
                                "Review it on the Storage page.", dedupe_key=f"plan:{plan['plan_id']}",
                                severity="warn"), ttl_s=6 * 3600)
            except Exception as e:  # noqa: BLE001
                self.errors.appendleft({"ts": time.time(), "error": f"storage: {e!r}"[:300]})
            tick += 1
            await asyncio.sleep(60)

    def storage_view(self) -> dict:
        with self.engine.connect() as c:
            from sqlalchemy import text as _t
            tables = [dict(r) for r in c.execute(_t(
                "SELECT tbl, COUNT(*) parts, SUM(rows) rows, SUM(bytes) bytes, SUM(sqlite_bytes_est) text_bytes, "
                "MIN(hour_start_ms) first_hour, MAX(hour_start_ms) last_hour FROM parquet_manifest GROUP BY tbl")).mappings()]
            samples = [dict(r) for r in c.execute(_t(
                "SELECT ts_ms, archive_bytes, free_bytes, sqlite_bytes, parquet_bytes, state FROM storage_samples "
                "ORDER BY ts_ms DESC LIMIT 288")).mappings()]
        for t in tables:
            t["compression_ratio"] = round(t["text_bytes"] / t["bytes"], 1) if t.get("text_bytes") and t["bytes"] else None
        v = self.guard.to_public()
        rot = {"runs_launched": self.rotation_runs,
               "running": self._rotate_proc is not None and self._rotate_proc.returncode is None,
               "parquet_parts": sum(t["parts"] for t in tables), "rows_in_parquet": sum(t["rows"] or 0 for t in tables)}
        v.update({"parquet_tables": tables, "samples": samples[::-1], "rotation": rot,
                  "dropped_rows_while_paused": self.archiver.dropped, "paused_tables": sorted(self.archiver.paused),
                  "focus_markets": len(self.focus), "focus_per_event": self.s.kqt_focus_per_event,
                  "delta_netting": self.netter.stats(),
                  "retention_plans": self.guard.list_plans(),
                  "manual_pauses": self.guard.manual_pauses(), "drop_log": self.guard.drop_log(),
                  "recording": {"focus_per_event": self.focus_k, "archive_depth_deltas": self.archive_deltas,
                                "archive_no_trade_decisions": self.archive_notrade,
                                "net_window_ms": self.netter.window_ms},
                  "pause_reasons": self.guard._pause_reasons,
                  "detail_candidates": len(self.guard.deletion_candidates())})
        return v

    # ------------------------------------------------------------------ health / kill switch
    def _health(self, name: str, ok: bool, detail: str) -> None:
        h = self.health[name]
        if h.ok != ok:
            h.since_ts = time.time()
            self._feed_event(name, "up" if ok else "down", detail)
            if not ok and self.start_network and time.time() - self.started_ts > 30:
                asyncio.ensure_future(self.notifier.send(Notification(
                    "feed", f"Feed down: {name}", detail, dedupe_key=f"feed:{name}:down", severity="warn"), ttl_s=600))
        h.ok, h.detail = ok, detail

    def _feed_event(self, feed: str, event: str, detail: str) -> None:
        self.archiver.put("feed_events", {"ts_ms": _ms(), "feed": feed, "event": event, "detail": detail[:500]})

    async def _health_loop(self) -> None:
        was_connected = False
        while True:
            st = self.ws.status()
            if st["connected"]:
                self._health("kalshi_ws", True, f"connected; last msg {st['last_msg_age_s']}s ago")
            else:
                self._health("kalshi_ws", False, st["last_error"] or "disconnected")
                if was_connected:
                    for b in self.books.values():
                        b.invalidate()  # deltas missed while down; snapshots restore on resubscribe
            was_connected = st["connected"]
            ages = {a.value: self.bench.for_asset(a).staleness_s() for a in Asset}
            fresh = [a for a, v in ages.items() if v is not None and v <= self.params.max_benchmark_age_s]
            self._health("benchmark", len(fresh) == len(ages),
                         f"fresh: {','.join(fresh) or 'none'}" + ("" if self.rest.authenticated else
                                                                  " (no credentials: official CF feed unavailable)"))
            await asyncio.sleep(5)

    async def set_kill_switch(self, on: bool, reason: str = "manual") -> dict:
        if on:
            self.risk.engage_kill_switch(reason)
            n = self.paper.cancel_all_pending(f"emergency stop: {reason}")
            self.archiver.put("audit_log", {"ts_ms": _ms(), "kind": "kill_switch_on",
                                            "data": {"reason": reason, "cancelled_pending": n}})
            await self.notifier.send(Notification("risk", "EMERGENCY STOP engaged",
                                                  f"{reason}. New orders disabled; {n} pending paper orders cancelled. "
                                                  "Executed positions are NOT reversed.",
                                                  dedupe_key=f"kill:{_ms()}", severity="critical"))
            return {"kill_switch": True, "cancelled_pending": n}
        self.risk.release_kill_switch()
        self.archiver.put("audit_log", {"ts_ms": _ms(), "kind": "kill_switch_off", "data": {"reason": reason}})
        return {"kill_switch": False}

    # ------------------------------------------------------------------ views
    def status(self) -> dict:
        now = time.time()
        assets = {}
        for a in Asset:
            ser = self.bench.for_asset(a)
            last = ser.last
            ref = self.ref.last.get(("coinbase", a))
            closes = sorted({m.close_ts for m in self.markets.values() if m.asset is a and m.close_ts and m.close_ts > now})
            est = self.vol.get(a)
            assets[a.value] = {
                "benchmark_index": BENCHMARK_INDEX[a],
                "benchmark_value": last.value if last else None,
                "benchmark_avg60": last.avg60 if last else None,
                "benchmark_age_s": None if last is None else round(ser.staleness_s(now), 2),
                "reference_coinbase": ref.price if ref else None,
                "next_close_ts": closes[0] if closes else None,
                "active_markets": sum(1 for m in self.markets.values() if m.asset is a and m.close_ts and m.close_ts > now),
                "vol": est.to_public() if est else None, "vol_note": self.vol_source_note.get(a),
                "news_risk": self.news.risk_for(a, upcoming=self.calendar),
                "momentum": self.momentum.get(a), "implied": self.implied.get(a.value),
                "conditions": self.conditions.get(a.value),
            }
        return {
            "ts": now, "mode": self.s.kqt_mode.value, "live_trading_enabled": False, "stage": 1,
            "market_data_env": self.md_env.value, "config_hash": self.config_hash,
            "health": {k: {"ok": v.ok, "detail": v.detail, "since": v.since_ts} for k, v in self.health.items()},
            "ws": self.ws.status(), "auth": self.auth_check, "discovery": self.discovery_info,
            "assets": assets, "paper": self.paper.summary(),
            "kill_switch": {"on": self.risk.kill_switch, "reason": self.risk.kill_reason},
            "archiver": {"rows_written": self.archiver.rows_written, "errors": self.archiver.errors,
                         "last_flush": self.archiver.last_flush_ts},
            "signal_cycle_ms": self.signal_cycle_ms,
            "storage": None if self.guard.last is None else {
                "state": self.guard.last.state, "archive_gb": round(self.guard.last.archive_bytes / 1e9, 2),
                "free_gb": round(self.guard.last.free_bytes / 1e9, 1), "reasons": self.guard.last.reasons},
            "opportunities": len(self.opportunities),
            "paper_blocked": self._paper_block_reason(),
            "exchange": self.exchange,
            "paper_auto_trade": bool(self.s.kqt_paper_auto_trade and self.store.data["paper"].get("auto_trade", True)),
            "paper_paused_entries_recorded": self.paused_entries,
            "telegram_bot": None if self.tg_bot is None else self.tg_bot.public(),
            "notifications": {"telegram": self.notifier.telegram_enabled, "telegram_sent": self.notifier.telegram_sent,
                              "telegram_errors": self.notifier.telegram_errors, "discord": self.notifier.discord_enabled,
                              "discord_sent": self.notifier.discord_sent, "last_error": self.notifier.last_error,
                              "sensitivity": self.store.data["notifications"]["sensitivity"],
                              "suppressed": self.alerts.suppressed, "tracked": len(self.alerts.state),
                              "alert_cycle_ms": self.alert_cycle_ms},
            "tiers": tier_counts(self.classes),
            "cross_corr": self.cross_corr,
            "errors": list(self.errors)[:10],
        }

    def _paper_block_reason(self) -> str | None:
        """Why the paper engine cannot open ANY new position right now (None if it can)."""
        if self.risk.kill_switch:
            return f"emergency stop engaged: {self.risk.kill_reason}"
        rt = self.paper.realized_today()
        if -rt >= self.risk.limits.daily_loss_cap:
            return (f"daily loss limit reached (−${-rt:.2f} ≥ ${self.risk.limits.daily_loss_cap:.2f}); "
                    f"resets {utc_reset_et()}")
        return None

    def market_rows(self) -> list[dict]:
        out = []
        now = time.time()
        exposure = self.paper.exposure()
        for m in sorted(self.markets.values(), key=lambda m: (m.asset.value, m.close_ts or 0, m.floor_strike or 0)):
            b = self.books.get(m.ticker)
            d = self.signals.get(m.ticker) or self.decisions.get(m.ticker)   # analysis view
            dx = self.decisions.get(m.ticker)                                   # execution view
            row = m.to_public()
            row.pop("rules_primary", None)
            row.update({
                "secs_to_close": None if not m.close_ts else round(m.close_ts - now, 1),
                "book_synced": bool(b and b.synced),
                "best_yes_bid": _s(b.best_yes_bid()) if b else None, "best_yes_ask": _s(b.best_yes_ask()) if b else None,
                "spread": _s(b.spread()) if b else None,
                "depth_yes": _s(b.depth("yes")) if b else None, "depth_no": _s(b.depth("no")) if b else None,
                "model_prob_yes": d.prob_yes if d else None, "uncertainty": d.uncertainty if d else None,
                "action": d.action if d else None, "side": d.side if d else None,
                "cons_ev_total": d.cons_ev_total if d else None,
                "reasons": d.reasons[:3] if d else [],
                "title": contract_title(m),
                "imbalance": b.imbalance() if b is not None and b.synced else None,
                "book_age_s": None if b is None or b.age_s() is None else round(b.age_s(), 1),
                "cons_ev_per_contract": d.cons_ev_per_contract if d else None,
                "entry_price": d.entry_price if d else None,
                "classification": self.classes.get(m.ticker),
                "exec_action": dx.action if dx else None,
                "execution": (self.classes.get(m.ticker) or {}).get("execution"),
                "kalshi_url": self.kalshi_url(m),
                "side_detail": _side_detail(d),
                "event_exposure": _f(exposure.by_event.get(m.event_ticker)) if exposure else None,
            })
            out.append(row)
        return out

    def inspect(self, ticker: str) -> dict | None:
        m = self.markets.get(ticker)
        if m is None:
            return None
        b = self.books.get(ticker)
        d = self.signals.get(ticker) or self.decisions.get(ticker)       # analysis decision (shown)
        dx = self.decisions.get(ticker)                                   # execution decision (paper orders)
        mo = self.model_outputs.get(ticker)
        outputs = []
        if mo:
            outputs.append(mo)
        if d and d.prob_yes is not None and b is not None:
            outputs.append(mispricing.evaluate(ticker, d.prob_yes, d.uncertainty or 0, b,
                                               self.bench.for_asset(m.asset).staleness_s(),
                                               self.implied.get(m.asset.value)).to_public())
        if b is not None:
            side = (d.side if d and d.side else "yes")
            outputs.append(microstructure.evaluate(b, self.flow, side, Decimal(d.qty if d and d.qty != "0" else "10"),
                                                   self.params.max_spread, self.params.min_depth,
                                                   self.params.max_book_age_s).to_public())
        outputs.append(momentum.output(m.asset.value, self.momentum.get(m.asset, {})).to_public())
        cross = [o.to_public() for o in self.cross_outputs if o.ticker and m.ticker in o.ticker or
                 (o.ticker == m.event_ticker)]
        fm = self.fee_for_series(m.series_ticker)
        return {"market": m.to_public(), "book": b.to_public(15) if b else None,
                "decision": d.to_public() if d else None, "strategies": outputs, "cross_strike": cross,
                "fees": {"model": "quadratic", "taker_coef": str(fm.taker_coef), "maker_coef": str(fm.maker_coef),
                         "multiplier": str(fm.multiplier), "verified_coefficients": True,
                         "source": "Kalshi Fee Schedule 7.7.26; standard series (not in Non-Standard list)",
                         "settlement_fee": "none",
                         "series_fee_type": (self.series_meta.get(m.series_ticker) or {}).get("fee_type")},
                "risk_limits": {"per_position_cap": str(self.risk.limits.per_position_cap),
                                "event_cap": str(self.risk.limits.event_cap),
                                "daily_loss_cap": str(self.risk.limits.daily_loss_cap),
                                "correlated_cap": str(self.risk.limits.correlated_cap)},
                "params": {k: str(v) for k, v in self.params.__dict__.items()},
                "news_risk": self.news.risk_for(m.asset, upcoming=self.calendar),
                "classification": self.classes.get(ticker),
                "conditions": self.conditions.get(m.asset.value),
                "reliability": {"research": self.research_brief.get(m.asset.value),
                                "paper": self.paper_by_asset().get(m.asset.value),
                                "status": "experimental — not statistically validated (Stage 2: 0/15 strategies)"},
                "warnings": self._warnings(m, d, b),
                "title": contract_title(m),
                "execution_decision": None if dx is None else {"action": dx.action, "reasons": dx.reasons,
                                                               "side": dx.side, "qty": dx.qty},
                "paper_status": self.paper_status_text(self.classes.get(ticker)),
                "detail": self.signal_detail(ticker)}

    def _warnings(self, m, d, b) -> list[str]:
        w = list((self.classes.get(m.ticker) or {}).get("caution_text", []))
        nr = self.news.risk_for(m.asset, upcoming=self.calendar)
        if nr.get("block"):
            w.append(f"News/macro block: {nr.get('reason')}")
        elif nr.get("elevated"):
            w.append("News risk elevated: uncertainty widened ×1.5")
        if b is not None and b.age_s() is not None and b.age_s() > 30:
            w.append(f"Order book {b.age_s():.0f}s old")
        if d is not None and d.secs_to_close is not None and d.secs_to_close < 300:
            w.append("Under 5 minutes to settlement: no new paper entries within 90 s of close")
        if not m.rule.verified:
            w.append(f"Settlement rule unverified: {m.rule.reason}")
        w.append("Model edge is unvalidated: Stage 2 backtests of the raw model lost money on 4/5 assets.")
        return w

    def paper_by_asset(self) -> dict:
        out: dict = {}
        for p in self.paper.positions.values():
            a = getattr(p, "asset", None)
            if not a:
                continue
            o = out.setdefault(a, {"settled": 0, "wins": 0, "realized_pnl": 0.0, "open": 0})
            if p.status == "open":
                o["open"] += 1
            else:
                o["settled"] += 1
                pnl = float(p.realized_pnl or 0)
                o["realized_pnl"] += pnl
                o["wins"] += pnl > 0
        return out

    def chart(self, ticker: str) -> dict | None:
        m = self.markets.get(ticker)
        if m is None:
            return None
        ser = self.bench.for_asset(m.asset)
        since = int((time.time() - 3 * 3600) * 1000)
        bench = [(t.source_ts_ms // 1000, t.value, t.avg60) for t in ser.ticks if t.source_ts_ms >= since]
        ref = [(t.ts_ms // 1000, t.price) for t in list(self.ref.history[m.asset])[-6000:] if t.ts_ms >= since]
        return {"ticker": ticker, "asset": m.asset.value, "strike_type": m.strike_type,
                "floor_strike": _s(m.floor_strike), "cap_strike": _s(m.cap_strike),
                "close_ts": m.close_ts, "window_start_ts": (m.close_ts - 60) if m.close_ts else None,
                "benchmark": bench, "reference": ref,
                "contract": list(self.price_hist.get(ticker, [])),
                "reference_vwap_60m": self.ref.rolling_vwap(m.asset, 60),
                "vol_per_sqrt_s": (self.vol.get(m.asset).best() * self.vol.get(m.asset).tod_factor)
                if self.vol.get(m.asset) and self.vol.get(m.asset).best() else None,
                "model": self.model_outputs.get(ticker),
                "trades": [(int(ts) // 1000, yp, c, s) for ts, yp, c, s in self.trades_hist.get(ticker, [])],
                "paper_orders": [o.to_public() for o in self.paper.orders.values() if o.ticker == ticker],
                "news": [n.to_public() for n in self.news.recent(100) if m.asset.value in n.assets
                         and n.published_ts_ms and n.published_ts_ms >= since],
                "signals": list(self.signal_events.get(ticker, ())),
                "classification": self.classes.get(ticker),
                "conditions": self.conditions.get(m.asset.value),
                "decision": None if self.decisions.get(ticker) is None else {
                    k: getattr(self.decisions[ticker], k) for k in ("action", "side", "entry_price", "prob_yes",
                                                                     "uncertainty", "cons_ev_per_contract", "reasons")},
                "ladder": self._ladder(m),
                "calendar": [e for e in self.calendar if since <= e["ts_ms"] <= int((time.time() + 6 * 3600) * 1000)],
                "title": contract_title(m)}

    def _ladder(self, m) -> list[dict]:
        """All strikes of this event: market mid vs model probability (model- vs market-implied distribution)."""
        out = []
        for t, x in self.markets.items():
            if x.event_ticker != m.event_ticker:
                continue
            b, d = self.books.get(t), self.decisions.get(t)
            mid = float(b.mid()) if b is not None and b.synced and b.spread() is not None else None
            out.append({"ticker": t, "strike_type": x.strike_type, "floor": _f(x.floor_strike), "cap": _f(x.cap_strike),
                        "mid": mid, "model": d.prob_yes if d else None,
                        "spread": _f(b.spread()) if b is not None and b.synced else None})
        return sorted(out, key=lambda r: (r["floor"] if r["floor"] is not None else -1e18, r["cap"] or 0))

    def integrity(self) -> dict:
        return integrity_report(self.engine)

    async def _broadcast(self) -> None:
        if not self.listeners:
            return
        payload = {"type": "tick", "status": self.status(),
                   "opportunities": [d.to_public() for d in self.opportunities[:25]]}
        for q in list(self.listeners):
            if q.full():
                continue
            q.put_nowait(payload)


def _ms() -> int:
    return int(time.time() * 1000)


def _s(x):
    return None if x is None else str(x)


def _f(x):
    return None if x is None else float(x)


def _iso_ts(s: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
