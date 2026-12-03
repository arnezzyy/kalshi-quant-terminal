from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation

ONE = Decimal("1")
ZERO = Decimal("0")


def D(x) -> Decimal:
    """Parse Kalshi fixed-point strings (prices '0.5600', counts '12.00') to Decimal. Never via float for strings."""
    if x is None or x == "":
        return ZERO
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        return Decimal(repr(x))
    try:
        return Decimal(str(x))
    except InvalidOperation as e:  # pragma: no cover
        raise ValueError(f"bad decimal {x!r}") from e


def ceil_to(x: Decimal, q: Decimal) -> Decimal:
    return (x / q).to_integral_value(rounding=ROUND_CEILING) * q


def floor_to(x: Decimal, q: Decimal) -> Decimal:
    return (x / q).to_integral_value(rounding=ROUND_FLOOR) * q


def now_ms() -> int:
    return int(time.time() * 1000)


def now_s() -> float:
    return time.time()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def ssl_context():
    """TLS context backed by certifi (python.org macOS builds ship without system CA certs)."""
    import ssl

    import certifi
    return ssl.create_default_context(cafile=certifi.where())
