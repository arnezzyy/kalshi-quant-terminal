"""Signal classification for the scanner, inspector and alerts.

Tiers (never stronger than the evidence):
- VALIDATED     a TRADE from a strategy whose registry status is validated-historical/forward. None exist today.
- EXPERIMENTAL  a TRADE from the decision engine (passes data, liquidity, uncertainty, fee and risk gates) whose strategy
                is NOT statistically validated → eligible for paper trading only.
- WATCHLIST     an interesting model–market discrepancy on a two-sided book that does NOT clear the executable-EV gates.
- NO_TRADE      everything else; the reasons say why.

`checks` are derived from decide()'s own gate reasons, so this module never re-implements or loosens a gate.
`cautions` carry the Stage 2 / 2.5 lessons; they label, they don't block (decide() and the risk manager are unchanged).
"""
from __future__ import annotations

from typing import Iterable

LOW_INFO_ASSETS = {"BTC", "ETH"}
CAUTION_TEXT = {
    "low_info_asset": "Stage 2.5: on fresh liquid quotes the model added ~no information beyond the market price for "
                      "BTC/ETH (β≈0.1, CI incl. 0).",
    "longshot": "Stage 2.5: taker buys priced below 70¢ lost 1–3¢/contract after fees (model-free, development data).",
    "wide_spread": "Stage 2.5: selections with spread ≥ 4¢ realized −2.5 to −8.2¢/contract.",
    "late": "Stage 2.5: decisions ≤ 10 min before close were the worst bucket on every asset.",
    "stale_book": "Order book older than 60 s — quote may not be executable.",
    "related_strikes": "Several strikes of this event qualify: they settle on the same price and are NOT independent bets.",
}
CHECK_PATTERNS = {
    "rules": ("rule unverified", "unsupported strike", "market status"),
    "benchmark": ("BENCHMARK_",),
    "model": ("no model forecast",),
    "book_fresh": ("order book not synced",),
    "spread": ("spread", "one-sided"),
    "liquidity": ("min depth",),
    "time": ("of settlement",),
    "news": ("news risk block",),
    "risk": ("cap exhausted", "emergency stop", "daily loss limit"),
    "edge": ("no side clears",),
}
EVIDENCE_NOTE = "No strategy is statistically validated (Stage 2: 0/15 met the frozen criteria). Paper only."


def checks_from_reasons(reasons: Iterable[str], action: str) -> dict:
    rs = [r for r in reasons]
    out = {k: not any(p in r for r in rs for p in pats) for k, pats in CHECK_PATTERNS.items()}
    out["edge"] = out["edge"] and action == "TRADE"
    return out


def cautions_for(asset: str, side_price: float | None, spread: float | None, secs_to_close: float | None,
                 book_age_s: float | None) -> list[str]:
    c = []
    if asset in LOW_INFO_ASSETS:
        c.append("low_info_asset")
    if side_price is not None and side_price < 0.70:
        c.append("longshot")
    if spread is not None and spread >= 0.04:
        c.append("wide_spread")
    if secs_to_close is not None and 0 < secs_to_close <= 600:
        c.append("late")
    if book_age_s is not None and book_age_s > 60:
        c.append("stale_book")
    return c


def classify(d: dict, *, mid: float | None, spread: float | None, book_age_s: float | None,
             validated: set[tuple[str, str]], strategy: str = "A_digital", version: str = "",
             watch_gap: float = 0.05) -> dict:
    """d = Decision.to_public(). Returns the classification record shown in UI / alerts."""
    action = d.get("action")
    side = d.get("side")
    p = d.get("prob_yes")
    checks = checks_from_reasons(d.get("reasons") or [], action or "")
    side_eval = (d.get("yes") if side == "yes" else d.get("no")) if side else None
    side_price = float(side_eval["avg_price"]) if side_eval and side_eval.get("avg_price") else None
    gap = None if (p is None or mid is None) else p - mid
    if action == "TRADE":
        tier = "VALIDATED" if (strategy, version) in validated else "EXPERIMENTAL"
    elif gap is not None and spread is not None and abs(gap) >= watch_gap and checks["rules"] and checks["benchmark"]:
        tier = "WATCHLIST"
        if side_price is None:                                         # price of the side the discrepancy favours
            side_price = (mid + spread / 2) if gap > 0 else (1 - mid + spread / 2)
    else:
        tier = "NO_TRADE"
    cautions = cautions_for(d.get("asset", ""), side_price, spread, d.get("secs_to_close"), book_age_s)
    label = {"VALIDATED": "VALIDATED STRATEGY SIGNAL", "EXPERIMENTAL": "EXPERIMENTAL PAPER-TRADE CANDIDATE",
             "WATCHLIST": "RESEARCH WATCHLIST", "NO_TRADE": "NO TRADE"}[tier]
    if tier == "WATCHLIST":
        blockers = [r for r in (d.get("reasons") or []) if "no side clears" not in r]
        why = (f"Model {p:.1%} vs market mid {mid:.1%} (gap {gap:+.1%}); not a paper candidate — "
               + (f"blocked by: {'; '.join(blockers[:2])}" if blockers else
                  "no side clears fees + uncertainty + executable-depth gates")
               + ". A discrepancy, not demonstrated executable value.")
    elif tier == "NO_TRADE":
        why = "; ".join((d.get("reasons") or [])[:3]) or "no executable edge"
    else:
        why = (f"BUY {side.upper()} ≤ {d.get('entry_price')}: conservative EV {d.get('cons_ev_per_contract')}/contract "
               f"after fees passes all engine gates.")
    return {"tier": tier, "label": label, "strategy": strategy, "version": version,
            "validated": tier == "VALIDATED", "side": side if tier in ("VALIDATED", "EXPERIMENTAL") else
            (("yes" if gap > 0 else "no") if tier == "WATCHLIST" else None),
            "side_price": side_price, "market_mid": mid, "model_minus_market": gap,
            "checks": checks, "cautions": cautions, "caution_text": [CAUTION_TEXT[c] for c in cautions],
            "why": why, "evidence": EVIDENCE_NOTE if tier != "VALIDATED" else "validated per registry"}


def mark_related(records: dict[str, dict], event_of: dict[str, str]) -> None:
    """Flag EXPERIMENTAL/WATCHLIST records that share an event with another flagged record (correlated strikes)."""
    by_ev: dict[str, list[str]] = {}
    for t, r in records.items():
        if r["tier"] in ("EXPERIMENTAL", "VALIDATED", "WATCHLIST"):
            by_ev.setdefault(event_of.get(t, t), []).append(t)
    for ev, ts in by_ev.items():
        if len(ts) > 1:
            for t in ts:
                r = records[t]
                if "related_strikes" not in r["cautions"]:
                    r["cautions"].append("related_strikes")
                    r["caution_text"].append(CAUTION_TEXT["related_strikes"])
                r["related"] = [x for x in ts if x != t]
