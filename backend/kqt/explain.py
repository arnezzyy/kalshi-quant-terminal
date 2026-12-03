"""Plain-English explanation of a signal: what the model sees, supporting and opposing factors (no hype)."""
from __future__ import annotations


def _strike_text(m) -> str:
    if m.strike_type == "between":
        return f"between {m.floor_strike} and {m.cap_strike}"
    if m.strike_type.startswith("greater"):
        return f"above {m.floor_strike}"
    return f"below {m.cap_strike}"


def explain(*, m, side: str, p_side: float | None, price: float | None, break_even: float | None, spot: float | None,
            sigma_dist: float | None, spread: float | None, depth: float | None, uncertainty: float | None,
            confidence: dict | None, states: list | None, news_risk: dict | None, tier: str, exec_status: str) -> dict:
    asset = m.asset.value
    sup, opp = [], []
    if spot is not None:
        where = f"{asset} is at {spot:,.4g}; the contract pays YES if the settlement average is {_strike_text(m)}"
        if sigma_dist is not None:
            where += f" ({abs(sigma_dist):.1f}σ {'above' if sigma_dist > 0 else 'below'} the nearest strike for the time left)"
        lead = where + "."
    else:
        lead = f"Contract pays YES if {asset}'s settlement average is {_strike_text(m)}."
    if p_side is not None and price is not None:
        verb = "higher" if p_side > price else "lower"
        lead += (f" The model estimates {side.upper()} at {p_side*100:.1f}%, {verb} than the {price*100:.1f}% implied by the "
                 f"executable {side.upper()} price.")
    if break_even is not None and p_side is not None and p_side > break_even:
        sup.append(f"model probability exceeds the all-in break-even ({break_even*100:.1f}%)")
    if spread is not None:
        (sup if spread <= 0.02 else opp).append(f"spread {spread*100:.0f}¢")
    if depth is not None:
        (sup if depth >= 20 else opp).append(f"{depth:.0f} contracts at the best ask")
    if uncertainty is not None:
        (sup if uncertainty <= 0.03 else opp).append(f"model uncertainty ±{uncertainty*100:.1f} pts")
    if price is not None and price < 0.70:
        opp.append("longshot-priced entry (historically lost 1–3¢/contract after fees)")
    if asset in ("BTC", "ETH"):
        opp.append(f"for {asset} the model showed no information beyond the market price out of sample")
    if states:
        bad = [s for s in states if s in ("volatile", "volatility expanding", "illiquid", "event risk")]
        if bad:
            opp.append("market conditions: " + ", ".join(bad))
    if news_risk and (news_risk.get("elevated") or news_risk.get("block")):
        opp.append(f"news/macro risk: {news_risk.get('reason') or 'elevated'}")
    if confidence and confidence.get("cap") and asset not in ("BTC", "ETH"):   # BTC/ETH already stated above
        opp.append(confidence["cap"])
    if tier == "WATCHLIST":
        opp.append("not executable at a reasonable price under current gates")
    caveat = "The probability model has not demonstrated consistent profitability; treat this as research, not advice."
    text = lead + (" Supporting: " + "; ".join(sup) + "." if sup else "") + \
        (" Against: " + "; ".join(opp) + "." if opp else "") + " " + caveat
    return {"summary": text, "lead": lead, "supporting": sup, "opposing": opp, "caveat": caveat,
            "paper_status": exec_status}
