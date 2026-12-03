"""NO-TRADE-by-default selection gate for research hypotheses and live shadow strategies (plan §4).

A candidate is a recommendation only if EVERY check passes; otherwise the result is NO_TRADE with reason codes.
Pure function — no I/O. It never loosens decide() or the risk manager; it is an additional, stricter layer.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ALLOWED_STATUSES_FOR_RECOMMENDATION = ("lockbox-confirmed", "forward-shadow", "validated-historical", "validated-forward")


@dataclass
class GateConfig:
    max_quote_age_s: float = 60.0
    max_benchmark_age_s: float = 5.0
    max_spread: float = 0.02
    min_depth: float = 10.0
    min_secs_to_close: float = 900.0
    min_side_price: float = 0.70           # taker buys below this need a hypothesis that explicitly covers them
    min_cons_edge: float = 0.01            # conservative probability − ask − fee
    sigma_band: tuple = (0.7, 1.3)
    max_event_cvar: float = 100.0
    allow_low_price: bool = False
    blocked_assets: tuple = ()


@dataclass
class GateResult:
    action: str
    reasons: list[str] = field(default_factory=list)
    cons_edge: float | None = None

    @property
    def trade(self) -> bool:
        return self.action == "TRADE"


def gate(c: dict, cfg: GateConfig, hypothesis_status: str) -> GateResult:
    """c: asset, side_price (ask of the side), fee, p_lo (conservative lower-bound probability of the side, already
    including shrinkage and the σ band), quote_age_s, benchmark_age_s, spread, depth, secs_to_close, rule_verified,
    hype_basis_flag, macro_blackout, event_cvar_after (joint CVaR if added)."""
    r: list[str] = []
    if hypothesis_status not in ALLOWED_STATUSES_FOR_RECOMMENDATION:
        r.append(f"STATUS: hypothesis is '{hypothesis_status}' — shadow log only")
    if c.get("asset") in cfg.blocked_assets:
        r.append("ASSET: no demonstrated incremental information for this asset")
    if not c.get("rule_verified", False):
        r.append("DATA: settlement rule unverified")
    if c.get("quote_age_s") is None or c["quote_age_s"] > cfg.max_quote_age_s:
        r.append(f"DATA: quote older than {cfg.max_quote_age_s:.0f}s")
    if c.get("benchmark_age_s") is None or c["benchmark_age_s"] > cfg.max_benchmark_age_s:
        r.append("DATA: official benchmark stale/unavailable")
    if c.get("hype_basis_flag"):
        r.append("DATA: settlement-source basis flag")
    if c.get("spread") is None or c["spread"] > cfg.max_spread + 1e-9:
        r.append(f"LIQUIDITY: spread above {cfg.max_spread*100:.0f}¢")
    if (c.get("depth") or 0) < cfg.min_depth:
        r.append(f"LIQUIDITY: depth below {cfg.min_depth:.0f}")
    if c.get("secs_to_close") is None or c["secs_to_close"] < cfg.min_secs_to_close:
        r.append(f"TIME: under {cfg.min_secs_to_close/60:.0f} min to close")
    if c.get("macro_blackout"):
        r.append("EVENT: scheduled macro release window")
    sp = c.get("side_price")
    if sp is None:
        r.append("PRICE: no executable ask")
    elif sp < cfg.min_side_price and not cfg.allow_low_price:
        r.append(f"PRICE: taker entry below {cfg.min_side_price:.2f} (longshot) not covered by this hypothesis")
    edge = None
    if c.get("p_lo") is not None and sp is not None:
        edge = c["p_lo"] - sp - (c.get("fee") or 0.0)
        if edge < cfg.min_cons_edge:
            r.append(f"EV: conservative edge {edge*100:.1f}¢ < {cfg.min_cons_edge*100:.1f}¢")
    else:
        r.append("EV: no conservative probability")
    if c.get("event_cvar_after") is not None and c["event_cvar_after"] > cfg.max_event_cvar:
        r.append("RISK: joint cross-asset CVaR cap")
    return GateResult("NO_TRADE" if r else "TRADE", r, edge)
