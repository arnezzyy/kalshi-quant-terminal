from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class StrategyOutput:
    """Common contract every strategy returns (master spec §3)."""
    strategy: str
    version: str
    ticker: str | None
    prob_yes: float | None              # probability forecast, or None for constraint-only strategies
    uncertainty: float | None           # 1-sigma uncertainty on prob_yes
    data_freshness_s: float | None      # age of the stalest critical input
    valid_until_ms: int
    features: dict = field(default_factory=dict)
    constraint: dict | None = None      # explicit trade constraint (e.g. executability gate)
    explanation: str = ""
    validated: bool = False             # passed Stage-2 validation? (always False in Stage 1)
    validation_note: str = "Not yet validated: Stage 2 walk-forward evaluation pending."
    suppressed: bool = False
    suppress_reason: str | None = None

    def to_public(self) -> dict:
        return asdict(self)
