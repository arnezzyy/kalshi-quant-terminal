"""Kalshi WebSocket client (docs: websockets/*).

- Authenticated handshake (KALSHI-ACCESS-* headers over GET /trade-api/ws/v2).
- Desired-state subscriptions, re-established after every reconnect.
- Per-subscription `seq` checking; an orderbook gap triggers `update_subscription{get_snapshot}`.
- Protocol pings answered automatically by `websockets`; we also ping to detect dead links.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Awaitable, Callable
from urllib.parse import urlparse

import websockets

from ..config import ENDPOINTS, KalshiEnv
from ..util import ssl_context
from .auth import KalshiSigner

log = logging.getLogger("kqt.kalshi.ws")

Handler = Callable[[dict], Awaitable[None]]


class SeqTracker:
    def __init__(self):
        self.last: dict[int, int] = {}
        self.gaps = 0

    def check(self, sid: int | None, seq: int | None) -> bool:
        """Return True if in order (or untracked); False on a gap. Resets on new sid."""
        if sid is None or seq is None:
            return True
        prev = self.last.get(sid)
        self.last[sid] = seq
        if prev is None or seq == prev + 1:
            return True
        if seq <= prev:  # duplicate/replay: treat as gap-free but don't regress
            self.last[sid] = prev
            return True
        self.gaps += 1
        return False

    def reset(self):
        self.last.clear()


class KalshiWS:
    def __init__(self, env: KalshiEnv, signer: KalshiSigner | None, handler: Handler,
                 connect=websockets.connect):
        self.env = env
        self.url = ENDPOINTS[env].ws_url
        self.signer = signer
        self.handler = handler
        self._connect = connect
        self._ws = None
        self._id = 0
        self.seq = SeqTracker()
        self.sids: dict[str, int] = {}          # channel -> sid
        self.book_tickers: set[str] = set()
        self.trade_tickers: set[str] = set()
        self.ticker_tickers: set[str] = set()
        self.index_ids: set[str] = set()
        self.want_lifecycle = True
        self.connected = False
        self.last_msg_s: float | None = None
        self.reconnects = 0
        self.last_error: str | None = None
        self._stop = asyncio.Event()
        self._send_lock = asyncio.Lock()

    # ---------- desired state ----------
    async def set_markets(self, tickers: set[str]) -> None:
        add = tickers - self.book_tickers
        remove = self.book_tickers - tickers
        self.book_tickers = set(tickers)
        self.trade_tickers = set(tickers)
        self.ticker_tickers = set(tickers)
        if not self.connected:
            return
        for ch in ("orderbook_delta", "trade", "ticker"):
            sid = self.sids.get(ch)
            if sid is None:
                if add:
                    await self._subscribe([ch], {"market_tickers": sorted(tickers)})
                continue
            if add:
                await self._cmd("update_subscription", {"sid": sid, "action": "add_markets",
                                                        "market_tickers": sorted(add)})
            if remove:
                await self._cmd("update_subscription", {"sid": sid, "action": "delete_markets",
                                                        "market_tickers": sorted(remove)})

    def set_indices(self, index_ids: set[str]) -> None:
        self.index_ids = set(index_ids)

    # ---------- protocol ----------
    async def _cmd(self, cmd: str, params: dict) -> int:
        self._id += 1
        msg = {"id": self._id, "cmd": cmd, "params": params}
        async with self._send_lock:
            if self._ws is not None:
                await self._ws.send(json.dumps(msg))
        return self._id

    async def _subscribe(self, channels: list[str], extra: dict | None = None) -> int:
        params = {"channels": channels}
        params.update(extra or {})
        return await self._cmd("subscribe", params)

    async def request_snapshots(self) -> None:
        sid = self.sids.get("orderbook_delta")
        if sid is not None and self.book_tickers:
            await self._cmd("update_subscription", {"sid": sid, "action": "get_snapshot",
                                                    "market_tickers": sorted(self.book_tickers)})

    async def _subscribe_all(self) -> None:
        if self.book_tickers:
            await self._subscribe(["orderbook_delta"], {"market_tickers": sorted(self.book_tickers)})
            await self._subscribe(["trade"], {"market_tickers": sorted(self.trade_tickers)})
            await self._subscribe(["ticker"], {"market_tickers": sorted(self.ticker_tickers)})
        if self.want_lifecycle:
            await self._subscribe(["market_lifecycle_v2"])
        if self.index_ids:
            await self._subscribe(["cfbenchmarks_value"], {"index_ids": sorted(self.index_ids)})

    def _headers(self) -> dict:
        if not self.signer:
            return {}
        return self.signer.headers("GET", urlparse(self.url).path)

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            if not self.signer:
                self.last_error = f"no {self.env.value} credentials: Kalshi WebSocket requires authentication"
                self.connected = False
                await asyncio.sleep(10)
                continue
            try:
                async with self._connect(self.url, additional_headers=self._headers(), ping_interval=20,
                                         ping_timeout=30, max_size=2 ** 24,
                                         ssl=ssl_context()) as ws:
                    self._ws = ws
                    self.connected = True
                    self.last_error = None
                    self.seq.reset()
                    self.sids.clear()
                    backoff = 1.0
                    log.info("kalshi ws connected (%s)", self.env.value)
                    await self._subscribe_all()
                    async for raw in ws:
                        self.last_msg_s = time.time()
                        try:
                            frame = json.loads(raw)
                        except ValueError:
                            continue
                        await self._on_frame(frame)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — any failure => reconnect
                self.last_error = repr(e)[:300]
                log.warning("kalshi ws error: %s", self.last_error)
            finally:
                self.connected = False
                self._ws = None
            if self._stop.is_set():
                break
            self.reconnects += 1
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 30.0)

    async def _on_frame(self, frame: dict) -> None:
        typ = frame.get("type")
        if typ == "subscribed":
            m = frame.get("msg") or {}
            if m.get("channel") is not None:
                self.sids[m["channel"]] = m.get("sid")
        elif typ == "error":
            log.warning("kalshi ws error frame: %s", frame)
        sid, seq = frame.get("sid"), frame.get("seq")
        if typ in ("orderbook_snapshot", "orderbook_delta"):
            ok = self.seq.check(sid, seq)
            if not ok:
                log.warning("orderbook seq gap on sid=%s; requesting snapshots", sid)
                frame = dict(frame)
                frame["_gap"] = True
                await self.handler(frame)
                await self.request_snapshots()
                return
        elif seq is not None:
            self.seq.check(sid, seq)
        await self.handler(frame)

    async def drop_connection(self) -> bool:
        """Operational test hook: close the current socket WITHOUT stopping, so the normal reconnect path runs."""
        if self._ws is None:
            return False
        await self._ws.close()
        return True

    async def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            await self._ws.close()

    def status(self) -> dict:
        return {
            "env": self.env.value, "connected": self.connected, "authenticated": self.signer is not None,
            "last_msg_age_s": None if self.last_msg_s is None else round(time.time() - self.last_msg_s, 2),
            "reconnects": self.reconnects, "seq_gaps": self.seq.gaps, "last_error": self.last_error,
            "subscriptions": dict(self.sids), "markets": len(self.book_tickers), "indices": sorted(self.index_ids),
        }
