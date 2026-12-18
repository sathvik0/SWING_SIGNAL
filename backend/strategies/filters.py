"""Global filters applied before any strategy sees a stock."""

from __future__ import annotations

import pandas as pd

from backend.core.config import FilterConfig
from backend.indicators import turnover_avg
from backend.strategies.base import ScanContext


def passes_global_filters(
    df: pd.DataFrame, ctx: ScanContext, cfg: FilterConfig
) -> tuple[bool, str | None]:
    """Returns (ok, reason_if_rejected). Uses bars up to the signal day only."""
    close = float(df["close"].iloc[-1])
    if close < cfg.min_price:
        return False, f"price ₹{close:.0f} < ₹{cfg.min_price:.0f}"
    to = turnover_avg(df["close"], df["volume"], cfg.turnover_lookback).iloc[-1]
    if pd.isna(to) or to < cfg.min_avg_turnover_cr * 1e7:
        return False, f"avg turnover below ₹{cfg.min_avg_turnover_cr:g} Cr"
    if cfg.market_filter and ctx.market_above_200dma is False:
        return False, "market filter: Nifty 50 below 200 DMA"
    return True, None


def window_has_anomaly(df: pd.DataFrame, ctx: ScanContext, bars: int) -> bool:
    """True if a recorded data anomaly (demerger, relisting...) falls in the last `bars`."""
    if not ctx.anomaly_dates:
        return False
    start = df.index[max(0, len(df) - bars)]
    return any(start <= d <= df.index[-1] for d in ctx.anomaly_dates)
