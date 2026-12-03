"""Signal-QUALITY confidence for experimental candidates (not the probability of winning, not proof of profit).

Points (documented; descriptive thresholds, not tuned for P&L):
  model uncertainty (1σ of P)   ≤ 2%: +2 · ≤ 5%: +1 · > 10%: −1
  ensemble agreement (range)    ≤ 3 pts: +1 · ≥ 8 pts: −1        (missing members → criterion unavailable)
  data freshness                book ≤ 5 s and official benchmark ≤ 2 s: +1 · book > 30 s: −2
  spread                        ≤ 2¢: +1 · ≥ 5¢: −1
  liquidity                     depth at ask ≥ 2 × illustrative size (and ≥ 20): +1 · < 10: −1
  margin after uncertainty      conservative edge ≥ 3¢: +1
  conditions                    news elevated/blocked: −1 · volatile / volatility expanding: −1
                                contrary taker order flow (|pressure| ≥ 0.5 against the side): −1 (risk only —
                                momentum/flow showed no out-of-sample predictive value, so it never ADDS points)
  Stage 2.5 lessons             entry < 70¢ (longshot): −1 · ≤ 10 min to close: −1
Score → HIGH ≥ 5 · MEDIUM 2–4 · LOW ≤ 1.
Cap by the strategy's OUT-OF-SAMPLE record for the asset (development data, X0 / Stage 2):
  β (model weight vs price) CI includes 0, or no positive realized edge → at most LOW (BTC, ETH, SOL today)
  β CI above 0 but realized edge not shown positive                    → at most MEDIUM (XRP, HYPE today)
  no out-of-sample record                                               → INSUFFICIENT DATA
Every level is labelled UNVALIDATED: no strategy has met the frozen criteria.
"""
from __future__ import annotations


def assess(*, uncertainty: float | None, members: dict | None, book_age_s: float | None, bench_age_s: float | None,
           spread: float | None, depth: float | None, qty: float | None, cons_edge: float | None,
           side_price: float | None, secs_to_close: float | None, news_risk: dict | None, states: list | None,
           oos: dict | None, flow_against: bool | None = None) -> dict:
    pts: list[tuple[str, int, str]] = []

    def add(name, p, note):
        pts.append((name, p, note))
    if uncertainty is None:
        return {"level": "INSUFFICIENT DATA", "label": "INSUFFICIENT DATA — UNVALIDATED", "score": None,
                "criteria": [], "cap": "no model uncertainty available"}
    add("uncertainty", 2 if uncertainty <= 0.02 else 1 if uncertainty <= 0.05 else -1 if uncertainty > 0.10 else 0,
        f"model 1σ {uncertainty*100:.1f}%")
    vals = [v for v in (members or {}).values() if isinstance(v, (int, float))]
    if len(vals) >= 2:
        rng = max(vals) - min(vals)
        add("agreement", 1 if rng <= 0.03 else -1 if rng >= 0.08 else 0, f"ensemble range {rng*100:.1f} pts")
    if book_age_s is not None:
        fresh = book_age_s <= 5 and (bench_age_s is not None and bench_age_s <= 2)
        add("freshness", 1 if fresh else -2 if book_age_s > 30 else 0,
            f"book {book_age_s:.0f}s, benchmark {('—' if bench_age_s is None else f'{bench_age_s:.1f}s')}")
    if spread is not None:
        add("spread", 1 if spread <= 0.02 else -1 if spread >= 0.05 else 0, f"spread {spread*100:.0f}¢")
    if depth is not None:
        q = max(1.0, qty or 0)
        add("liquidity", 1 if depth >= max(2 * q, 20) else -1 if depth < 10 else 0, f"{depth:.0f} at ask")
    if cons_edge is not None:
        add("margin", 1 if cons_edge >= 0.03 else 0, f"conservative edge {cons_edge*100:.1f}¢")
    if news_risk and (news_risk.get("block") or news_risk.get("elevated")):
        add("news", -1, "news/macro risk elevated")
    if states and any(s in ("volatile", "volatility expanding") for s in states):
        add("volatility", -1, "volatility elevated")
    if flow_against:
        add("order flow", -1, "taker order flow against this side (risk signal)")
    if side_price is not None and side_price < 0.70:
        add("longshot", -1, f"entry {side_price:.2f} < 0.70 (Stage 2.5: lost 1–3¢)")
    if secs_to_close is not None and secs_to_close <= 600:
        add("late", -1, "≤ 10 min to close (worst historical bucket)")
    score = sum(p for _, p, _ in pts)
    level = "HIGH" if score >= 5 else "MEDIUM" if score >= 2 else "LOW"
    cap, cap_note = level, None
    beta = (oos or {}).get("beta_fresh")
    realized = ((oos or {}).get("selection") or {}).get("realized_edge_ci")
    if not oos or (not beta and not realized):
        cap, cap_note = "INSUFFICIENT DATA", "no out-of-sample record for this asset"
    elif not beta or beta.get("lo") is None or beta["lo"] <= 0 or not realized or realized.get("lo") is None:
        cap, cap_note = "LOW", "model showed no reliable information beyond the price out of sample"
    elif realized["lo"] <= 0:
        cap, cap_note = "MEDIUM", "some information beyond the price, but no positive realized edge out of sample"
    order = {"INSUFFICIENT DATA": -1, "LOW": 0, "MEDIUM": 1, "HIGH": 2}
    final = cap if order[cap] < order[level] else level
    return {"level": final, "label": f"{final} — UNVALIDATED", "score": score, "raw_level": level,
            "criteria": [{"name": n, "points": p, "note": t} for n, p, t in pts], "cap": cap_note}
