"""Official Kalshi contract links.

Kalshi's API exposes no contract URL (only series PDFs). The public site's canonical event page is
    https://kalshi.com/markets/{series_ticker}/{series-slug}/{event_ticker}     (all lower case)
Verified 2026-11-27/28 in a real browser for KXBTCD, KXBTC, KXETH, KXSOLD, KXSOLE, KXXRPD, KXHYPED and KXHYPE events (all five assets): each URL opened the matching event
("BTC price today at 6pm EST", "SOL price range today at 6pm EST", …), and kalshi.com canonicalizes the slug (a wrong
slug redirects to the correct page for the same event ticker). The slug rule below reproduces the canonical slug
("Bitcoin price Above/below" → "bitcoin-price-abovebelow"). Individual strikes are listed on the event page; no
documented per-strike deep link exists, so alerts also name the strike and the market ticker.
"""
from __future__ import annotations

import re

BASE = "https://kalshi.com/markets"
VERIFIED_NOTE = "event page (pattern verified 2026-11-27; slug canonicalized by kalshi.com)"


def series_slug(title: str | None, series_ticker: str) -> str:
    if not title:
        return series_ticker.lower()                      # kalshi.com redirects to the canonical slug
    t = re.sub(r"[^a-z0-9\s-]", "", title.lower())        # punctuation is deleted, not hyphenated ("above/below")
    return re.sub(r"[\s-]+", "-", t).strip("-") or series_ticker.lower()


def kalshi_event_url(series_ticker: str | None, event_ticker: str | None, series_title: str | None = None) -> str | None:
    """Canonical event URL from API identifiers, or None if identifiers are missing (then show the ticker instead)."""
    if not series_ticker or not event_ticker or not event_ticker.upper().startswith(series_ticker.upper() + "-"):
        return None
    return f"{BASE}/{series_ticker.lower()}/{series_slug(series_title, series_ticker)}/{event_ticker.lower()}"
