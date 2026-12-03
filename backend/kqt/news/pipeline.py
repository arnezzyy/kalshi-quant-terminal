"""Strategy F (Stage 1 scope) — news & volatility-regime intelligence as a RISK FILTER.

- Sources: permitted public RSS feeds (crypto press, Federal Reserve, SEC) + an optional user-maintained
  scheduled-macro-event calendar (config/macro_calendar.json). External content is untrusted: we store only
  title/link/time/source and derived keyword tags; nothing in it is ever executed or used to authorise trades.
- Dedupe: canonical-URL hash + 64-bit SimHash of the normalised title (near-duplicates within 24h merged).
- Publication time verification: must parse, not be >5 min in the future, not >7 days older than fetch.
- Output: per-asset news-risk state (elevated / block) consumed by the decision engine. No directional use.
"""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import feedparser
import httpx

from ..config import PROJECT_ROOT, Asset

log = logging.getLogger("kqt.news")

FEEDS: dict[str, str] = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "The Block": "https://www.theblock.co/rss.xml",
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "SEC": "https://www.sec.gov/news/pressreleases.rss",
}

ASSET_PATTERNS: dict[Asset, re.Pattern] = {
    Asset.BTC: re.compile(r"\b(bitcoin|btc)\b", re.I),
    Asset.ETH: re.compile(r"\b(ether|ethereum|eth)\b", re.I),
    Asset.SOL: re.compile(r"\b(solana|sol)\b", re.I),
    Asset.XRP: re.compile(r"\b(xrp|ripple)\b", re.I),
    Asset.HYPE: re.compile(r"\b(hyperliquid|hype)\b", re.I),
}

CATEGORIES: list[tuple[str, re.Pattern, float]] = [
    ("macro_rates", re.compile(r"\b(fomc|federal reserve|fed (?:chair|rate|decision|minutes)|rate (?:cut|hike|decision)|powell|interest rates?)\b", re.I), 0.7),
    ("macro_data", re.compile(r"\b(cpi|inflation|pce|nonfarm|payrolls|jobs report|unemployment rate|gdp)\b", re.I), 0.6),
    ("exchange_incident", re.compile(r"\b(hack(?:ed)?|exploit|outage|halt(?:ed|s)? (?:withdrawals|trading)|insolven|drained|breach)\b", re.I), 0.85),
    ("regulatory", re.compile(r"\b(sec|cftc|lawsuit|sues|charges|regulat\w+|ban(?:s|ned)?|etf (?:approv|reject|denied))\b", re.I), 0.55),
    ("liquidation", re.compile(r"\b(liquidat\w+|crash(?:es|ed)?|plunge[sd]?|surge[sd]?|soar(?:s|ed)?)\b", re.I), 0.5),
    ("ecosystem", re.compile(r"\b(upgrade|hard fork|mainnet|unlock|airdrop|listing|delist)\b", re.I), 0.35),
]
MACRO = {"macro_rates", "macro_data"}


@dataclass
class NewsItem:
    id: str
    source: str
    title: str
    url: str
    published_ts_ms: int | None
    fetched_ts_ms: int
    assets: list[str]
    category: str
    significance: float
    time_verified: bool
    summary: str = ""
    simhash: str = ""
    scheduled: bool = False

    def to_public(self) -> dict:
        return asdict(self)


def canonical_url(u: str) -> str:
    p = urlsplit(u.strip())
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", ""))


def normalise_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", t.lower()).strip()


def simhash64(text: str) -> int:
    toks = normalise_title(text).split()
    shingles = [" ".join(toks[i:i + 2]) for i in range(max(1, len(toks) - 1))] or [""]
    v = [0] * 64
    for s in shingles:
        h = int.from_bytes(hashlib.md5(s.encode()).digest()[:8], "big")
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    return sum(1 << i for i in range(64) if v[i] > 0)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def classify(title: str, summary: str = "") -> tuple[list[str], str, float]:
    text = f"{title} {summary}"
    assets = [a.value for a, pat in ASSET_PATTERNS.items() if pat.search(text)]
    cat, sig = "general", 0.2
    for name, pat, s in CATEGORIES:
        if pat.search(text) and s > sig:
            cat, sig = name, s
    if cat in MACRO and not assets:
        assets = [a.value for a in Asset]  # macro affects all crypto
    return assets, cat, sig


def verify_time(published_ms: int | None, fetched_ms: int) -> bool:
    if published_ms is None:
        return False
    if published_ms > fetched_ms + 5 * 60_000:
        return False
    if published_ms < fetched_ms - 7 * 86_400_000:
        return False
    return True


def _strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s or "").strip()[:500]


class NewsStore:
    def __init__(self, dedupe_window_s: int = 86400):
        self.items: dict[str, NewsItem] = {}
        self._hashes: list[tuple[int, int]] = []  # (simhash, ts_ms)
        self.dedupe_window_ms = dedupe_window_s * 1000
        self.source_status: dict[str, dict] = {}
        self.duplicates_dropped = 0

    def add(self, it: NewsItem) -> bool:
        if it.id in self.items:
            self.duplicates_dropped += 1
            return False
        sh = int(it.simhash, 16) if it.simhash else simhash64(it.title)
        ts = it.published_ts_ms or it.fetched_ts_ms
        for h, t in self._hashes:
            if abs(ts - t) < self.dedupe_window_ms and hamming(h, sh) <= 3:
                self.duplicates_dropped += 1
                return False
        self.items[it.id] = it
        self._hashes.append((sh, ts))
        if len(self._hashes) > 5000:
            self._hashes = self._hashes[-3000:]
        return True

    def recent(self, limit: int = 200) -> list[NewsItem]:
        return sorted(self.items.values(), key=lambda x: x.published_ts_ms or x.fetched_ts_ms, reverse=True)[:limit]

    def risk_for(self, asset: Asset, now_ms: int | None = None, upcoming: list[dict] | None = None) -> dict:
        """Elevated if a verified significant item hit within 30 min; block if a ≥0.8 item within 10 min or a
        scheduled macro release falls inside the next 10 minutes."""
        now_ms = now_ms or int(time.time() * 1000)
        hits = []
        for it in self.items.values():
            if not it.time_verified or asset.value not in it.assets:
                continue
            age_min = (now_ms - (it.published_ts_ms or 0)) / 60000
            if 0 <= age_min <= 30 and it.significance >= 0.5:
                hits.append((age_min, it))
        block = any(a <= 10 and it.significance >= 0.8 for a, it in hits)
        reason = None
        for ev in upcoming or []:
            mins = (ev["ts_ms"] - now_ms) / 60000
            if -5 <= mins <= 10:
                block, reason = True, f"scheduled: {ev['title']} in {mins:.0f} min"
        if block and reason is None:
            reason = next(it.title for a, it in sorted(hits, key=lambda h: h[0]) if it.significance >= 0.8)
        return {"elevated": bool(hits) or block, "block": block, "reason": reason,
                "items": [{"title": it.title, "age_min": round(a, 1), "significance": it.significance,
                           "category": it.category} for a, it in sorted(hits, key=lambda h: h[0])[:5]]}


def parse_feed(source: str, content: bytes, fetched_ms: int) -> list[NewsItem]:
    fp = feedparser.parse(content)
    out = []
    for e in fp.entries[:60]:
        title = (e.get("title") or "").strip()
        link = e.get("link") or ""
        if not title or not link:
            continue
        tm = e.get("published_parsed") or e.get("updated_parsed")
        pub = int(calendar.timegm(tm) * 1000) if tm else None
        summary = _strip_html(e.get("summary", ""))
        assets, cat, sig = classify(title, summary)
        cid = hashlib.sha256(canonical_url(link).encode()).hexdigest()[:32]
        out.append(NewsItem(cid, source, title, link, pub, fetched_ms, assets, cat, sig,
                            verify_time(pub, fetched_ms), summary[:300], format(simhash64(title), "016x")))
    return out


def load_calendar(path: Path | None = None) -> list[dict]:
    """User-maintained scheduled macro events: [{"title": "...", "ts_utc": "2026-12-10T19:00:00Z"}]."""
    path = path or PROJECT_ROOT / "config" / "macro_calendar.json"
    if not path.exists():
        return []
    from datetime import datetime
    try:
        raw = json.loads(path.read_text())
        return [{"title": e["title"], "ts_ms": int(datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp() * 1000)}
                for e in raw.get("events", [])]
    except Exception as e:  # noqa: BLE001
        log.warning("macro calendar unreadable: %r", e)
        return []


async def poll_feeds(client: httpx.AsyncClient, store: NewsStore) -> list[NewsItem]:
    fetched = int(time.time() * 1000)
    new: list[NewsItem] = []

    async def one(source: str, url: str):
        try:
            r = await client.get(url, timeout=15, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 (compatible; kalshi-quant-terminal/0.1)"})
            r.raise_for_status()
            items = parse_feed(source, r.content, fetched)
            store.source_status[source] = {"ok": True, "ts_ms": fetched, "items": len(items)}
            return items
        except Exception as e:  # noqa: BLE001
            store.source_status[source] = {"ok": False, "ts_ms": fetched, "error": repr(e)[:160]}
            return []

    results = await asyncio.gather(*(one(s, u) for s, u in FEEDS.items()))
    for items in results:
        for it in items:
            if store.add(it):
                new.append(it)
    return new
