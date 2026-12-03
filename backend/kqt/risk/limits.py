"""Independent hard risk controls. Every new order (paper now, live later) must pass `RiskManager.check`.

Limits are the MIN of the percentage cap (of allocated capital) and the dollar cap.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from ..util import ZERO


@dataclass
class RiskLimits:
    capital: Decimal
    per_position_pct: Decimal
    per_position_usd: Decimal
    event_pct: Decimal
    event_usd: Decimal
    daily_loss_pct: Decimal
    daily_loss_usd: Decimal
    correlated_crypto_pct: Decimal
    no_open_within_s: int

    @property
    def per_position_cap(self) -> Decimal:
        return min(self.capital * self.per_position_pct, self.per_position_usd)

    @property
    def event_cap(self) -> Decimal:
        return min(self.capital * self.event_pct, self.event_usd)

    @property
    def daily_loss_cap(self) -> Decimal:
        return min(self.capital * self.daily_loss_pct, self.daily_loss_usd)

    @property
    def correlated_cap(self) -> Decimal:
        return self.capital * self.correlated_crypto_pct


@dataclass
class Exposure:
    """Max-loss exposure of open positions (cash at risk)."""
    by_event: dict[str, Decimal] = field(default_factory=dict)
    by_market_side: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    total_crypto: Decimal = ZERO
    realized_today: Decimal = ZERO


@dataclass
class RiskCheck:
    ok: bool
    max_additional_risk: Decimal
    reasons: list[str]


class RiskManager:
    def __init__(self, limits: RiskLimits):
        self.limits = limits
        self.kill_switch = False
        self.kill_reason: str | None = None
        self.kill_ts: float | None = None
        self.violations: list[dict] = []

    def engage_kill_switch(self, reason: str) -> None:
        self.kill_switch = True
        self.kill_reason = reason
        self.kill_ts = time.time()

    def release_kill_switch(self) -> None:
        self.kill_switch = False
        self.kill_reason = None

    def check(self, *, event_ticker: str, ticker: str, side: str, proposed_risk: Decimal,
              secs_to_close: float, exposure: Exposure) -> RiskCheck:
        L = self.limits
        reasons: list[str] = []
        if self.kill_switch:
            reasons.append(f"emergency stop engaged: {self.kill_reason}")
        if secs_to_close < L.no_open_within_s:
            reasons.append(f"within {L.no_open_within_s}s of settlement")
        if -exposure.realized_today >= L.daily_loss_cap:
            reasons.append(f"daily loss limit reached ({-exposure.realized_today} ≥ {L.daily_loss_cap})")
        room_pos = L.per_position_cap - exposure.by_market_side.get((ticker, side), ZERO)
        room_evt = L.event_cap - exposure.by_event.get(event_ticker, ZERO)
        room_corr = L.correlated_cap - exposure.total_crypto
        room_daily = L.daily_loss_cap + exposure.realized_today  # remaining loss budget
        room = min(room_pos, room_evt, room_corr, room_daily)
        if room_pos <= 0:
            reasons.append("per-position cap exhausted")
        if room_evt <= 0:
            reasons.append("event exposure cap exhausted")
        if room_corr <= 0:
            reasons.append("correlated crypto exposure cap exhausted")
        if proposed_risk > room and room > 0:
            pass  # caller sizes down to max_additional_risk
        ok = not reasons and room > 0
        return RiskCheck(ok, max(room, ZERO), reasons)

    def record_violation(self, kind: str, detail: str) -> None:
        self.violations.append({"ts": datetime.now(timezone.utc).isoformat(), "kind": kind, "detail": detail})
        self.violations = self.violations[-200:]


ACCOUNT_STATE_REASONS = ("emergency stop engaged", "within ", "daily loss limit reached", "per-position cap exhausted",
                         "event exposure cap exhausted", "correlated crypto exposure cap exhausted")


def is_account_state_reason(r: str) -> bool:
    """Reasons that depend on the PAPER ACCOUNT (execution permission), not on the market, data or model."""
    return r.startswith(ACCOUNT_STATE_REASONS)


class AnalysisRisk:
    """Sizing for INFORMATIONAL signals only: no account-state gates (daily loss, kill switch, exposure caps), size
    illustrated at the per-position cap. It must never be passed to the paper engine — order authorization always uses
    the real RiskManager (which the paper engine re-checks at fill time)."""

    kill_switch = False

    def __init__(self, limits: RiskLimits):
        self.limits = limits

    def check(self, *, event_ticker: str, ticker: str, side: str, proposed_risk: Decimal, secs_to_close: float,
              exposure: Exposure) -> RiskCheck:
        return RiskCheck(True, self.limits.per_position_cap, [])
