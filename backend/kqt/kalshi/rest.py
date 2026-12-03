"""Async Kalshi REST client with token-bucket rate limiting, jittered backoff and environment isolation.

Order *writes* are deliberately not implemented for sending in Stage 1: `create_order` raises
`LiveTradingDisabled` unconditionally. Paper trading never touches this client's write path.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

import httpx

from ..config import ENDPOINTS, KalshiEnv, Settings
from .auth import KalshiSigner

log = logging.getLogger("kqt.kalshi.rest")


class LiveTradingDisabled(RuntimeError):
    pass


class KalshiAPIError(RuntimeError):
    def __init__(self, status: int, body: Any):
        super().__init__(f"Kalshi API {status}: {body}")
        self.status = status
        self.body = body


class TokenBucket:
    def __init__(self, rate_per_s: float, capacity: float | None = None):
        self.rate = rate_per_s
        # capacity must hold at least one token, otherwise rates < 1/s can never acquire (deadlock found 2026-11-23)
        self.capacity = max(1.0, capacity or rate_per_s)
        self.tokens = self.capacity
        self.ts = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, n: float = 1.0) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.ts) * self.rate)
                self.ts = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                await asyncio.sleep((n - self.tokens) / self.rate)


class KalshiREST:
    def __init__(self, env: KalshiEnv, settings: Settings, signer: KalshiSigner | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.env = env
        self.endpoints = ENDPOINTS[env]
        self.settings = settings
        self.signer = signer
        self._client = httpx.AsyncClient(base_url=self.endpoints.rest_base, timeout=15.0, transport=transport,
                                         headers={"User-Agent": "kalshi-quant-terminal/0.1"})
        self._bucket = TokenBucket(settings.kqt_rest_read_rps, capacity=settings.kqt_rest_read_rps)
        self.last_ok_ts: float | None = None
        self.last_error: str | None = None

    @classmethod
    def from_settings(cls, env: KalshiEnv, settings: Settings, **kw) -> "KalshiREST":
        kid, path = settings.key_for(env)
        signer = KalshiSigner.from_file(kid, path) if (kid and path) else None
        return cls(env, settings, signer=signer, **kw)

    @property
    def authenticated(self) -> bool:
        return self.signer is not None

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                       auth: bool = False, retries: int = 4) -> dict:
        # STAGE 1 HARD GATE (defense in depth): the client is read-only. No POST/PUT/PATCH/DELETE can reach
        # Kalshi from any code path, in any environment, regardless of configuration.
        if method.upper() != "GET":
            raise LiveTradingDisabled(f"Stage 1 is read-only: refusing {method.upper()} {path}")
        if auth and not self.signer:
            raise KalshiAPIError(401, f"no {self.env.value} credentials configured")
        attempt = 0
        while True:
            await self._bucket.acquire()
            headers = self.signer.headers(method, self.endpoints.rest_base + path) if auth else {}
            try:
                r = await self._client.request(method, path, params=params, json=json, headers=headers)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                self.last_error = f"transport: {e!r}"
                if attempt >= retries:
                    raise
                await asyncio.sleep(min(8.0, 0.5 * 2 ** attempt) + random.random() * 0.25)
                attempt += 1
                continue
            if r.status_code == 429 or r.status_code >= 500:
                self.last_error = f"HTTP {r.status_code}"
                if attempt >= retries:
                    raise KalshiAPIError(r.status_code, r.text[:500])
                # Kalshi 429s carry no Retry-After: jittered exponential backoff.
                await asyncio.sleep(min(8.0, 0.5 * 2 ** attempt) + random.random() * 0.5)
                attempt += 1
                continue
            if r.status_code >= 400:
                self.last_error = f"HTTP {r.status_code}"
                try:
                    body = r.json()
                except ValueError:
                    body = r.text[:500]
                raise KalshiAPIError(r.status_code, body)
            self.last_ok_ts = time.time()
            self.last_error = None
            return r.json() if r.content else {}

    # ---------- public market data ----------
    async def get_series(self, series_ticker: str) -> dict:
        return (await self._request("GET", f"/series/{series_ticker}"))["series"]

    async def get_events(self, **params) -> list[dict]:
        return await self._paginate("/events", "events", params)

    async def get_markets(self, **params) -> list[dict]:
        return await self._paginate("/markets", "markets", params)

    async def get_market(self, ticker: str) -> dict:
        return (await self._request("GET", f"/markets/{ticker}"))["market"]

    async def get_orderbook(self, ticker: str, depth: int = 0) -> dict:
        params = {"depth": depth} if depth else None
        return await self._request("GET", f"/markets/{ticker}/orderbook", params=params)

    async def get_trades(self, **params) -> list[dict]:
        return await self._paginate("/markets/trades", "trades", params, max_pages=5)

    async def _paginate(self, path: str, key: str, params: dict, max_pages: int = 20) -> list[dict]:
        out: list[dict] = []
        cursor = None
        for _ in range(max_pages):
            p = {k: v for k, v in params.items() if v is not None}
            if cursor:
                p["cursor"] = cursor
            data = await self._request("GET", path, params=p)
            out.extend(data.get(key) or [])
            cursor = data.get("cursor")
            if not cursor:
                break
        return out

    # ---------- authenticated reads ----------
    async def get_balance(self) -> dict:
        return await self._request("GET", "/portfolio/balance", auth=True)

    async def get_positions(self) -> dict:
        return await self._request("GET", "/portfolio/positions", auth=True)

    async def get_orders(self, **params) -> dict:
        return await self._request("GET", "/portfolio/orders", params=params, auth=True)

    async def get_fills(self, **params) -> dict:
        return await self._request("GET", "/portfolio/fills", params=params, auth=True)

    # ---------- writes: hard-disabled in Stage 1 ----------
    async def create_order(self, *_, **__) -> dict:
        raise LiveTradingDisabled(
            "Order submission is disabled in Stage 1. Real orders require Stage 3 acceptance and explicit authorization.")

    async def cancel_order(self, *_, **__) -> dict:
        raise LiveTradingDisabled("Order cancellation via API is disabled in Stage 1 (no live orders exist).")


async def cf_history(rest: "KalshiREST", index_id: str, timespan: str = "HOUR", timestamp_iso: str | None = None) -> dict:
    """CF Benchmarks history passthrough (50 read tokens; requires auth + entitlement)."""
    params = {"id": index_id, "timespan": timespan}
    if timestamp_iso:
        params["timestamp"] = timestamp_iso
    return await rest._request("GET", "/cfbenchmarks/history/values", params=params, auth=True)
