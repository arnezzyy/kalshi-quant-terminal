"""Opportunity alert engine: turns per-cycle classified candidates into a small number of useful notifications.

Spam control: preset filters → per-(contract, side) state → new / material improvement (after cooldown) / invalidation
→ event grouping (one alert per event per cycle; related strikes listed, not sent separately) → hourly cap.
Quiet hours and channel/category routing are applied when dispatching (Terminal._route).
Every alert states its classification; nothing is ever labelled VALIDATED unless the classifier said so.
"""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone

from ..settings_store import CONFIDENCE_ORDER
from ..timefmt import et_time
from .notifier import Notification

TIER_TAG = {"VALIDATED": "VALIDATED", "EXPERIMENTAL": "EXPERIMENTAL", "WATCHLIST": "WATCHLIST"}
TIER_NOTE = {"VALIDATED": "validated strategy signal",
             "EXPERIMENTAL": "experimental paper-trade candidate — NOT statistically validated",
             "WATCHLIST": "research watchlist — discrepancy only, no demonstrated executable value"}


def disqualify_reason(c: dict, preset: dict, cats: dict, monitored: set[str]) -> str | None:
    """None if the candidate passes the user's alert filters, else the first failing filter (plain language)."""
    if c["asset"] not in monitored:
        return f"{c['asset']} not monitored"
    if c["secs_to_close"] is None or c["secs_to_close"] < preset["min_secs_to_close"]:
        return f"EXPIRING: under {preset['min_secs_to_close'] // 60} min to close"
    if c.get("spread") is None or c["spread"] > preset["max_spread"] + 1e-9:
        sp = "—" if c.get("spread") is None else f"{c['spread'] * 100:.0f}¢"
        return f"spread {sp} above {preset['max_spread'] * 100:.0f}¢"
    blocked = [x for x in c.get("cautions", []) if x in preset["block_cautions"]]
    if blocked:
        return f"caution: {', '.join(blocked)}"
    if preset.get("max_book_age_s") is not None and c.get("book_age_s") is not None \
            and c["book_age_s"] > preset["max_book_age_s"]:
        return f"quote {c['book_age_s']:.0f}s old (max {preset['max_book_age_s']}s)"
    if preset.get("block_news") and c.get("news_risk"):
        return "news/macro risk active"
    if preset.get("block_volatile") and any(s in ("volatile", "volatility expanding") for s in (c.get("states") or [])):
        return "volatility regime elevated"
    if c["tier"] in ("EXPERIMENTAL", "VALIDATED"):
        if not cats.get("experimental", True):
            return "experimental alerts disabled"
        if preset.get("require_asset_evidence") and not c.get("asset_evidence"):
            return (f"{c['asset']}: model showed no information beyond the market price out of sample "
                    "(strict mode requires it)")
        if preset.get("block_contrary_flow") and c.get("flow_against"):
            return "taker order flow is against this side"
        need = preset.get("min_confidence")
        lvl = (c.get("confidence") or {}).get("level", "INSUFFICIENT DATA")
        if need and CONFIDENCE_ORDER.get(lvl, 0) < CONFIDENCE_ORDER.get(need, 0):
            return f"signal confidence {lvl} below {need}"
        if c.get("cons_ev") is None or c["cons_ev"] < preset["min_cons_ev"]:
            return f"conservative edge {((c.get('cons_ev') or 0)*100):.1f}¢ below {preset['min_cons_ev']*100:.0f}¢"
        if (c.get("depth") or 0) < preset["min_depth"]:
            return f"depth {c.get('depth') or 0:.0f} below {preset['min_depth']}"
        if c.get("uncertainty") is not None and c["uncertainty"] > preset["max_uncertainty"]:
            return f"model uncertainty {c['uncertainty']*100:.1f}% above {preset['max_uncertainty']*100:.0f}%"
        return None
    if c["tier"] == "WATCHLIST":
        if not cats.get("watchlist", False):
            return "watchlist alerts disabled"
        if abs(c.get("gap") or 0) < preset["watchlist_min_gap"]:
            return f"model–market gap below {preset['watchlist_min_gap']*100:.0f} pts"
        return None
    return "no longer a candidate"


def qualifies(c: dict, preset: dict, cats: dict, monitored: set[str]) -> bool:
    return disqualify_reason(c, preset, cats, monitored) is None


def settlement_group(c: dict) -> str:
    """Contracts on the same asset and close time settle on the SAME price: one alert per group."""
    return f"{c['asset']}:{int(c.get('close_ts') or 0)}"


def rank_score(c: dict) -> float:
    """Ranking among qualified candidates: conservative edge, weighted by signal confidence, damped by spread and
    uncertainty. Ordering only — not a probability of profit."""
    w = {"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.4}.get((c.get("confidence") or {}).get("level"), 0.2)
    return (c.get("cons_ev") or 0) * w / (1 + 10 * (c.get("spread") or 0)) / (1 + 10 * (c.get("uncertainty") or 0))


def _score(c: dict) -> float:
    return (c.get("cons_ev") or 0) if c["tier"] != "WATCHLIST" else abs(c.get("gap") or 0)


def _utc(ts: float) -> str:          # name kept for callers; displays US Eastern
    return et_time(ts, seconds=True)


def _h(x) -> str:
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _pct(x, d=1):
    return "—" if x is None else f"{x * 100:.{d}f}%"


def _usd(x, sign=False):
    if x is None:
        return "—"
    if not sign:
        return f"${x:.2f}"
    return f"+${x:.2f}" if x >= 0 else f"−${-x:.2f}"


def alert_fields(c: dict, kind: str, dashboard_url: str, related: list[dict] | None = None,
                 prev: dict | None = None) -> list[tuple[str, str]]:
    """Ordered (label, value) pairs shared by the plain-text and Telegram renderings."""
    side = (c.get("side") or "?").upper()
    mins = max(0, int((c.get("secs_to_close") or 0) // 60))
    exe = c["tier"] in ("EXPERIMENTAL", "VALIDATED")
    f: list[tuple[str, str]] = [
        ("Asset", c["asset"]), ("Contract", c.get("title") or c["ticker"]), ("Ticker", c["ticker"]),
        ("Direction", side),
        ("Expires", f"{et_time(c['close_ts'])} · {mins} min left"),
    ]
    if exe:
        f += [("Entry price (best ask)", f"{_usd(c.get('price'))}" + (f" · limit ≤ ${c['limit_price']}" if c.get("limit_price") else "")),
              ("Model probability", f"{_pct(c.get('p_win'))} (conservative {_pct(c.get('p_win_conservative'))})"),
              ("Market-implied probability", _pct(c.get("price"))),
              ("Break-even probability", _pct(c.get("break_even"))),
              ("Estimated net edge", f"{_usd(c.get('ev_point'), True)}/contract (conservative {_usd(c.get('cons_ev'), True)})"),
              ("Return on capital at risk", _pct(c.get("return_on_risk"))),
              ("Fees / slippage", f"~{_usd(c.get('fee_per_contract'))}/contract · slippage {_usd(c.get('slippage'))}")]
    else:
        f += [("Ask (recommended side)", _usd(c.get("price"))),
              ("Model vs market", f"{_pct(c.get('model_p_side'))} vs {_pct(c.get('market_p_side'))}"),
              ("Executable", "NO — " + (c.get("why") or "fails the executable-value gates"))]
    dep = "—" if c.get("depth") is None else f"{c['depth']:.0f}"
    spr = "—" if c.get("spread") is None else f"{c['spread'] * 100:.0f}¢"
    f += [("Liquidity / spread", f"{dep} contracts at best ask · spread {spr}")]
    if exe and c.get("qty"):
        f.append(("Illustrative size", f"{c['qty']} contracts · max loss {_usd(c.get('max_loss'))} (paper risk limits)"))
    conf = c.get("confidence") or {}
    f.append(("Confidence", (conf.get("label") or "INSUFFICIENT DATA — UNVALIDATED") + " (signal quality, not win probability)"))
    if kind == "opportunity_improved" and prev:
        f.append(("Change", f"conservative edge {_usd(prev.get('cons_ev'), True)} → {_usd(c.get('cons_ev'), True)}"))
    return f


def format_top(c: dict, kind: str, dashboard_url: str, related: list[dict] | None = None,
               prev: dict | None = None) -> Notification:
    """'TOP OPPORTUNITY' layout for qualified experimental/validated candidates (Telegram HTML + plain text)."""
    side = (c.get("side") or "?").upper()
    mins = max(0, int((c.get("secs_to_close") or 0) // 60))
    conf = (c.get("confidence") or {}).get("level") or "UNVERIFIED"
    validated = c["tier"] == "VALIDATED"
    rec_tag = "VALIDATED" if validated else "EXPERIMENTAL"
    lim = c.get("limit_price")
    lim_c = None if lim in (None, "") else float(lim)
    expl = c.get("explanation") or {}
    sup = (expl.get("supporting") or [])[:2]
    opp = (expl.get("opposing") or [])[:2]
    fields = [
        ("Asset", c["asset"]), ("Contract", c.get("title") or c["ticker"]),
        ("Recommendation", f"BUY {side} — {rec_tag}"),
        ("Signal confidence", f"{conf}" + ("" if validated else " — EXPERIMENTAL / UNVALIDATED")),
        ("Model win probability", _pct(c.get("p_win"))),
        ("Conservative win probability", _pct(c.get("p_win_conservative"))),
        ("Kalshi entry price", _usd(c.get("price"))),
        ("Suggested maximum entry limit", _usd(lim_c)),
        ("Break-even probability after fees", _pct(c.get("break_even"))),
        ("Conservative net expected edge", f"{_usd(c.get('cons_ev'), True)} per contract"),
        ("Available liquidity", f"{c.get('depth') or 0:.0f} contracts"),
        ("Spread", "—" if c.get("spread") is None else f"{c['spread'] * 100:.0f}¢"),
        ("Time remaining", f"{mins} minutes (closes {et_time(c['close_ts'])})"),
        ("Hypothetical maximum position size", f"{c.get('qty') or 0} contracts"),
        ("Maximum potential loss", _usd(c.get("max_loss"))),
    ]
    if kind == "opportunity_improved" and prev:
        fields.append(("Change", f"conservative edge {_usd(prev.get('cons_ev'), True)} → {_usd(c.get('cons_ev'), True)}"))
    why = [expl.get("lead") or expl.get("summary") or ""]
    if c.get("evidence"):
        why.append("Historical evidence: " + c["evidence"])
    if c.get("ev_reason"):
        why.append(c["ev_reason"])
    rec = (f"{'Validated' if validated else 'Experimental'} BUY {side} candidate at a limit of "
           f"{(lim_c or c.get('price') or 0) * 100:.0f}¢ or better. Current model estimates positive net expected value, "
           "but statistical profitability has not been validated." if not validated else
           f"BUY {side} at a limit of {(lim_c or 0) * 100:.0f}¢ or better (validated strategy). Review before any action.")
    url = c.get("kalshi_url")
    strike = c.get("title") or c["ticker"]
    link_plain = (f"{url} — opens the official event page; select “{strike}” (ticker {c['ticker']})" if url else
                  f"No verified link — search Kalshi for {c['ticker']}")
    track = c.get("track_record") or "No out-of-sample record."
    paper = c.get("paper_status") or ""
    snap = et_time(c["snapshot_ts"], seconds=True)
    head = "📈 KALSHI QUANT — IMPROVED OPPORTUNITY" if kind == "opportunity_improved" else "🚨 KALSHI QUANT — TOP OPPORTUNITY"
    plain = [head, ""] + [f"{k}: {v}" for k, v in fields]
    plain += ["", "WHY THIS TRADE WAS FLAGGED", *why]
    plain += ["Supporting: " + ("; ".join(sup) or "—"), "Opposing: " + ("; ".join(opp) or "—")]
    plain += ["", "RECOMMENDATION", rec, "", "KALSHI CONTRACT LINK", link_plain, "", "MODEL TRACK RECORD", track]
    if related:
        plain += ["", f"Also qualifying on the same settlement ({len(related)}): "
                  + ", ".join(r["ticker"] for r in related[:4]) + " — same outcome, not independent bets."]
    plain += ["", f"Paper: {paper}", f"Snapshot {snap} · dashboard (this Mac): {dashboard_url}/inspector?ticker={c['ticker']}"]
    H = [f"<b>{_h(head)}</b>", ""]
    H += [f"<b>{_h(k)}:</b> {_h(v)}" for k, v in fields]
    H += ["", "<b>WHY THIS TRADE WAS FLAGGED</b>", *[_h(w) for w in why if w],
          "✅ <b>Supporting:</b> " + _h("; ".join(sup) or "—"), "⚠️ <b>Opposing:</b> " + _h("; ".join(opp) or "—"),
          "", "<b>RECOMMENDATION</b>", _h(rec), "", "<b>KALSHI CONTRACT LINK</b>",
          (f'<a href="{_h(url)}">Open on Kalshi</a> — select “{_h(strike)}” (<code>{_h(c["ticker"])}</code>)' if url else
           f"No verified link — search Kalshi for <code>{_h(c['ticker'])}</code>"),
          "", "<b>MODEL TRACK RECORD</b>", _h(track)]
    if related:
        H += ["", _h(f"Also qualifying on the same settlement ({len(related)}): "
                     + ", ".join(r['ticker'] for r in related[:4]) + " — same outcome, not independent bets.")]
    H += ["", f"<i>Paper: {_h(paper)}</i>", f"<i>Snapshot {snap} · /why {_h(c['ticker'])}</i>"]
    return Notification(kind, f"[TOP {rec_tag}] BUY {side} · {c['asset']} · {c['ticker']}", "\n".join(plain),
                        dedupe_key=f"{kind}:{c['ticker']}:{c.get('side')}:{int(c['snapshot_ts'])}",
                        expires_ms=int(c["close_ts"] * 1000), severity="info",
                        data={"ticker": c["ticker"], "event": c.get("event"), "tier": c["tier"], "side": c.get("side"),
                              "cons_ev": c.get("cons_ev"), "kalshi_url": url, "confidence": conf,
                              "link": f"{dashboard_url}/inspector?ticker={c['ticker']}",
                              "related": [r["ticker"] for r in related or []], "html": "\n".join(H)})


def format_alert(c: dict, kind: str, dashboard_url: str, related: list[dict] | None = None,
                 prev: dict | None = None, layout: str = "top") -> Notification:
    if layout == "top" and c["tier"] in ("EXPERIMENTAL", "VALIDATED") and kind in ("opportunity", "opportunity_improved"):
        return format_top(c, kind, dashboard_url, related, prev)
    side = (c.get("side") or "?").upper()
    exe = c["tier"] in ("EXPERIMENTAL", "VALIDATED")
    tag = TIER_TAG[c["tier"]]
    head = {"opportunity_improved": "IMPROVED OPPORTUNITY"}.get(kind) or (
        "EXPERIMENTAL OPPORTUNITY" if c["tier"] == "EXPERIMENTAL" else
        "VALIDATED-STRATEGY SIGNAL" if c["tier"] == "VALIDATED" else "RESEARCH WATCHLIST — NOT EXECUTABLE")
    icon = "📈" if kind == "opportunity_improved" else "🚨" if exe else "🔎"
    title = f"[{tag}] {'IMPROVED · ' if kind == 'opportunity_improved' else ''}{c['asset']} {side} · {c['ticker']}"
    fields = alert_fields(c, kind, dashboard_url, related, prev)
    expl = (c.get("explanation") or {}).get("summary") or c.get("why") or ""
    rec = (f"Experimental {side} candidate. Review before any action — not a proven profitable trade."
           if c["tier"] == "EXPERIMENTAL" else
           f"{side} signal from a validated strategy. Review before any action." if c["tier"] == "VALIDATED" else
           "Research only — no trade. Shown because the model and market disagree, not because value is executable.")
    url = c.get("kalshi_url")
    dash = f"{dashboard_url}/inspector?ticker={c['ticker']}"
    tail = []
    if c.get("track_record"):
        tail.append(("TRACK RECORD", c["track_record"]))
    if c.get("caution_text"):
        tail.append(("CAUTIONS", " | ".join(c["caution_text"])))
    if related:
        tail.append(("RELATED STRIKES", f"{len(related)} more in this event ({', '.join(r['ticker'].split('-')[-1] for r in related[:6])}) "
                                        "— same settlement price, NOT independent bets."))
    tail.append(("PAPER STATUS", c.get("paper_status") or "—"))
    snap = et_time(c["snapshot_ts"], seconds=True)
    plain = [f"{icon} KALSHI QUANT — {head}", f"Classification: {TIER_NOTE[c['tier']]}"]
    plain += [f"{k}: {v}" for k, v in fields]
    plain += ["", "WHY IT WAS FLAGGED:", expl, "", "RECOMMENDATION:", rec]
    plain += [f"{k}: {v}" for k, v in tail]
    plain += [f"Kalshi contract: {url} (event page; strike/ticker {c['ticker']})" if url else
              f"Kalshi contract: no verified link — ticker {c['ticker']}", f"Strategy: {c.get('strategy')} {c.get('version')}",
              f"Snapshot: {snap}", f"Open: {dash}"]
    html = [f"{icon} <b>KALSHI QUANT — {_h(head)}</b>", ""]
    html += [f"<b>{_h(k)}:</b> {_h(v)}" for k, v in fields]
    html += ["", "<b>WHY IT WAS FLAGGED:</b>", _h(expl), "", "<b>RECOMMENDATION:</b>", _h(rec)]
    for k, v in tail:
        html += ["", f"<b>{_h(k)}:</b>", _h(v)]
    html += ["", "<b>KALSHI CONTRACT:</b>",
             (f'<a href="{_h(url)}">Open this event on Kalshi</a> — then select {_h(c.get("title") or c["ticker"])}'
              if url else f"No verified link — search Kalshi for <code>{_h(c['ticker'])}</code>"),
             "", f'<b>DASHBOARD</b> (this Mac): <a href="{_h(dash)}">inspector</a> · {_h(c.get("strategy"))} {_h(c.get("version"))} · {snap}']
    return Notification(kind, title, "\n".join(plain),
                        dedupe_key=f"{kind}:{c['ticker']}:{c.get('side')}:{int(c['snapshot_ts'])}",
                        expires_ms=int(c["close_ts"] * 1000), severity="info",
                        data={"ticker": c["ticker"], "event": c["event"], "tier": c["tier"], "side": c.get("side"),
                              "cons_ev": c.get("cons_ev"), "link": dash, "kalshi_url": url,
                              "confidence": (c.get("confidence") or {}).get("level"),
                              "related": [r["ticker"] for r in related or []], "html": "\n".join(html)})


class AlertEngine:
    """Debounced, rate-limited alert state machine.

    pending (qualifies, not yet confirmed) --confirm_s--> alerted --improves after cooldown--> improved alert
    alerted --stops qualifying for grace_s--> invalidated (one grouped notice per event, counts toward the cap)
    Re-qualifying within the cooldown after an alert is silent (no flip-flop spam)."""

    def __init__(self):
        self.state: dict[str, dict] = {}          # key -> {first, last_ok, last_sent, suppressed, cons_ev, gap, close_ts, c}
        self.recent: dict[str, float] = {}        # key -> last alert time (survives invalidation, for cooldown)
        self.sent: deque = deque()                # delivered alert timestamps (hourly cap)
        self.suppressed = {"hourly_limit": 0, "flicker": 0}
        self._limit_notice_ts = 0.0

    def _hourly_ok(self, now: float, limit: int) -> bool:
        while self.sent and self.sent[0] < now - 3600:
            self.sent.popleft()
        return len(self.sent) < limit

    def _limit_notice(self, now: float, cfg: dict, out: list) -> None:
        if now - self._limit_notice_ts > 3600:
            self._limit_notice_ts = now
            out.append(Notification("risk", "Alert limit reached",
                                    f"Hourly alert limit ({cfg['hourly_limit']}) reached; further alerts this hour are "
                                    "kept in the dashboard alert center only.",
                                    dedupe_key=f"limit:{int(now // 3600)}", severity="warn"))

    def evaluate(self, candidates: list[dict], cfg: dict, preset: dict, monitored: set[str], dashboard_url: str,
                 now: float | None = None, engine_reason: dict | None = None) -> list[Notification]:
        """engine_reason: ticker -> the decision engine's current reason, for contracts no longer candidates."""
        now = now or time.time()
        cats = cfg["categories"]
        cooldown = float(cfg["cooldown_min"]) * 60
        material = float(cfg["material_ev_cents"]) / 100
        confirm_s = float(cfg.get("confirm_s", 20))
        grace_s = float(cfg.get("invalid_grace_s", 60))
        limit = int(cfg["hourly_limit"])
        out: list[Notification] = []
        for k in [k for k, t in self.recent.items() if now - t > max(cooldown, 3600)]:
            del self.recent[k]
        engine_reason = engine_reason or {}
        q, why_not = {}, {}
        for c in candidates:
            k = f"{c['ticker']}:{c.get('side')}"
            r = disqualify_reason(c, preset, cats, monitored)
            if r is None:
                q[k] = c
            else:
                why_not[k] = r

        # ---- not qualifying any more: invalidate only after the grace period
        inval: dict[str, list[dict]] = {}
        for k in list(self.state):
            if k in q:
                continue
            st = self.state[k]
            if st["close_ts"] <= now:
                del self.state[k]                          # expired at close: silent
                continue
            reason = why_not.get(k) or engine_reason.get(st["c"]["ticker"]) or "no longer passes the decision engine"
            st["why_not"] = reason
            expiring = reason.startswith("EXPIRING")
            if now - st["last_ok"] < grace_s and not expiring:
                continue                                   # brief flicker: keep tracking, no alert
            del self.state[k]
            if st.get("last_sent") and not st.get("suppressed") and cats.get("invalid", True):
                inval.setdefault((st["c"]["event"], expiring), []).append(st)
        for (ev, expiring), sts in inval.items():
            if not self._hourly_ok(now, limit):
                self.suppressed["hourly_limit"] += 1
                self._limit_notice(now, cfg, out)
                continue
            self.sent.append(now)
            c0 = sts[0]["c"]
            lines = [f"• {s['c']['ticker']} {(s['c'].get('side') or '').upper()} — {s['why_not']}" for s in sts[:6]]
            if expiring:
                kind, title = "opportunity_expired", f"[EXPIRED] {c0['asset']} · {len(sts)} contract(s) in {ev}"
                head = "The alert window has ended (too close to settlement for your settings)."
            else:
                kind, title = "opportunity_invalid", f"[NO LONGER VALID] {c0['asset']} · {len(sts)} contract(s) in {ev}"
                head = f"No longer meets your {cfg['sensitivity']} alert criteria for {grace_s:.0f}s:"
            out.append(Notification(
                kind, title, head + "\n" + "\n".join(lines) +
                f"\nClassification was: {TIER_NOTE[c0['tier']]}.\nOpen: {dashboard_url}/inspector?ticker={c0['ticker']}",
                dedupe_key=f"inv:{ev}:{int(now)}:{int(expiring)}", expires_ms=int(sts[0]["close_ts"] * 1000),
                data={"ticker": c0["ticker"], "tier": c0["tier"], "event": ev, "contracts": [s["c"]["ticker"] for s in sts],
                      "reasons": [s["why_not"] for s in sts]}))

        # ---- qualifying: confirm, then alert; improvements after cooldown
        fire: dict[str, list[tuple[str, dict, dict | None]]] = {}
        for k, c in q.items():
            st = self.state.get(k)
            if st is None:
                st = self.state[k] = {"first": now, "last_ok": now, "last_sent": self.recent.get(k), "suppressed": False,
                                      "cons_ev": c.get("cons_ev"), "gap": c.get("gap"), "close_ts": c["close_ts"], "c": c}
                if st["last_sent"] is not None:
                    self.suppressed["flicker"] += 1        # re-qualified within cooldown: silent
                    continue
            st["last_ok"], st["c"], st["close_ts"] = now, c, c["close_ts"]
            if st["last_sent"] is None:
                if now - st["first"] >= confirm_s:
                    fire.setdefault(settlement_group(c), []).append(("watchlist" if c["tier"] == "WATCHLIST" else "opportunity", c, None))
                continue
            if now - st["last_sent"] < cooldown or not cats.get("improved", True):
                continue
            better = ((c.get("cons_ev") or 0) - (st.get("cons_ev") or 0) >= material if c["tier"] != "WATCHLIST"
                      else abs(c.get("gap") or 0) - abs(st.get("gap") or 0) >= material)
            if better:
                fire.setdefault(settlement_group(c), []).append(("opportunity_improved", c, {"cons_ev": st.get("cons_ev") or 0}))

        for ev, items in sorted(fire.items(), key=lambda kv: -max(rank_score(x[1]) for x in kv[1])):
            items.sort(key=lambda x: (rank_score(x[1]), _score(x[1])), reverse=True)
            grouped = cfg.get("group_by_event", True)
            batch = [(items[0][0], items[0][1], items[0][2], [x[1] for x in items[1:]])] if grouped else \
                [(k_, c_, p_, []) for k_, c_, p_ in items]
            for kind_, c_, prev_, rel in batch:
                keys = [f"{x['ticker']}:{x.get('side')}" for x in [c_] + rel]
                ok = self._hourly_ok(now, limit)
                for kk in keys:
                    st = self.state[kk]
                    st["last_sent"], st["suppressed"] = now, not ok
                    st["cons_ev"], st["gap"] = st["c"].get("cons_ev"), st["c"].get("gap")
                    self.recent[kk] = now
                if not ok:
                    self.suppressed["hourly_limit"] += 1
                    self._limit_notice(now, cfg, out)
                    continue
                self.sent.append(now)
                out.append(format_alert(c_, kind_, dashboard_url, rel, prev_))
        return out


def in_quiet_hours(qh: dict, now_local: datetime) -> bool:
    if not qh.get("enabled"):
        return False
    h1, m1 = map(int, qh["start"].split(":"))
    h2, m2 = map(int, qh["end"].split(":"))
    a, b, t = h1 * 60 + m1, h2 * 60 + m2, now_local.hour * 60 + now_local.minute
    return (a <= t < b) if a < b else (t >= a or t < b)
