"""Position sizing: fixed-fractional risk with a cap on position value."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from backend.core.config import SizingConfig


@dataclass(frozen=True)
class PositionSize:
    qty: int
    capital_required: float
    risk_amount: float  # ₹ lost if stopped out at the stop price
    risk_pct: float  # of capital
    rr_target1: float | None
    rr_target2: float | None
    capped: bool  # True if the max-position cap reduced the quantity

    def to_dict(self) -> dict:
        return asdict(self)


def size_position(
    entry: float,
    stop: float,
    cfg: SizingConfig,
    target1: float | None = None,
    target2: float | None = None,
) -> PositionSize:
    if entry <= 0 or stop <= 0 or stop >= entry:
        raise ValueError(f"invalid long levels: entry={entry}, stop={stop}")
    rps = entry - stop
    risk_budget = cfg.capital * cfg.risk_pct / 100
    qty_risk = math.floor(risk_budget / rps)
    qty_cap = math.floor(cfg.capital * cfg.max_position_pct / 100 / entry)
    qty = max(0, min(qty_risk, qty_cap))
    rr = lambda t: round((t - entry) / rps, 2) if t is not None else None  # noqa: E731
    return PositionSize(
        qty=qty,
        capital_required=round(qty * entry, 2),
        risk_amount=round(qty * rps, 2),
        risk_pct=round(qty * rps / cfg.capital * 100, 3),
        rr_target1=rr(target1),
        rr_target2=rr(target2),
        capped=qty_cap < qty_risk,
    )
