"""Shared building blocks for strategy modules: indicator frame, level calculators."""

from __future__ import annotations

from typing import Any

import pandas as pd

from backend import indicators as ind
from backend.strategies.base import ScanContext, Signal, Strategy

FRAME_COLUMNS = ("sma5", "sma50", "sma200", "ema20", "rsi2", "rsi14", "atr14", "vol_ratio")


def frame(df: pd.DataFrame) -> pd.DataFrame:
    """OHLCV plus the indicators most strategies use (computed on bars <= T only).

    Idempotent: a frame that already has the columns (the runner computes them once per
    stock and shares them between strategies) is returned unchanged.
    """
    if all(c in df.columns for c in FRAME_COLUMNS):
        return df
    out = df.copy()
    c, h, lo, v = out["close"], out["high"], out["low"], out["volume"]
    out["sma5"] = ind.sma(c, 5)
    out["sma50"] = ind.sma(c, 50)
    out["sma200"] = ind.sma(c, 200)
    out["ema20"] = ind.ema(c, 20)
    out["rsi2"] = ind.rsi(c, 2)
    out["rsi14"] = ind.rsi(c, 14)
    out["atr14"] = ind.atr(h, lo, c, 14)
    out["vol_ratio"] = ind.volume_ratio(v, 50)
    return out


def base_features(f: pd.DataFrame, ctx: ScanContext) -> dict[str, Any]:
    """Features recorded on every signal (used later for the historical hit rate)."""
    x = f.iloc[-1]
    regime = ctx.market_above_200dma
    return {
        "rsi2": _r(x.rsi2, 1),
        "rsi14": _r(x.rsi14, 1),
        "atr_pct": _r(x.atr14 / x.close * 100),
        "volume_ratio": _r(x.vol_ratio),
        "dist_200dma_pct": _r((x.close / x.sma200 - 1) * 100, 1),
        "market_regime": None if regime is None else ("bull" if regime else "bear"),
    }


def _r(v, nd: int = 2):
    return None if v is None or pd.isna(v) else round(float(v), nd)


def trend_signal(
    strat: Strategy,
    f: pd.DataFrame,
    ctx: ScanContext,
    entry: float,
    rationale: str,
    swing_level: float | None = None,
    features: dict[str, Any] | None = None,
) -> Signal | None:
    """Buy-stop at `entry`; stop = the tighter (higher) of the swing low and
    entry - atr_mult x ATR(14); T1 = 2R, T2 = 3R (trend exit rules in docs/PLAN.md)."""
    p = strat.params
    x = f.iloc[-1]
    if swing_level is None:
        swing_level = float(f["low"].iloc[-p.get("swing_bars", 10):].min())
    swing_stop = swing_level * (1 - p.get("stop_buffer_pct", 0.1) / 100)
    atr_stop = entry - p.get("atr_mult", 1.5) * float(x.atr14)
    stop = round(max(swing_stop, atr_stop), 2)
    entry = round(entry, 2)
    risk = entry - stop
    if risk <= 0 or pd.isna(risk):
        return None
    t1r, t2r = p.get("target1_r", 2.0), p.get("target2_r", 3.0)
    return Signal(
        ticker=ctx.symbol,
        date=f.index[-1].date(),
        strategy=strat.key,
        category=strat.category,
        entry_trigger=entry,
        stop=stop,
        target1=round(entry + t1r * risk, 2),
        target2=round(entry + t2r * risk, 2),
        exit_rule=(
            f"Stop = tighter of swing low and {p.get('atr_mult', 1.5):g}× ATR. Book 50% at "
            f"T1 ({t1r:g}R); trail the rest with the 20 EMA (exit on a close below it) "
            f"or exit at T2 ({t2r:g}R)."
        ),
        rationale=rationale,
        entry_type="stop",
        valid_days=1,
        features={**base_features(f, ctx), **(features or {})},
    )


def mean_reversion_signal(
    strat: Strategy,
    f: pd.DataFrame,
    ctx: ScanContext,
    rationale: str,
    exit_text: str,
    target_estimate: float | None = None,
    entry_type: str = "open",
    features: dict[str, Any] | None = None,
) -> Signal | None:
    """Enter at the next open (reference = today's close); disaster stop
    disaster_atr x ATR(14) below; rule-based exit plus a time stop."""
    p = strat.params
    x = f.iloc[-1]
    entry = round(float(x.close), 2)
    stop = round(entry - p.get("disaster_atr", 3.0) * float(x.atr14), 2)
    if not 0 < stop < entry:
        return None
    t1 = round(float(target_estimate), 2) if target_estimate is not None else None
    if t1 is not None and (pd.isna(t1) or t1 <= entry):
        t1 = None
    days = p.get("time_stop_days", 10)
    return Signal(
        ticker=ctx.symbol,
        date=f.index[-1].date(),
        strategy=strat.key,
        category=strat.category,
        entry_trigger=entry,
        stop=stop,
        target1=t1,
        target2=None,
        exit_rule=(
            f"{exit_text} Time stop {days} days; disaster stop "
            f"{p.get('disaster_atr', 3.0):g}× ATR below entry."
            + (" T1 shown is today's estimate of the exit level." if t1 is not None else "")
        ),
        rationale=rationale,
        entry_type=entry_type,  # type: ignore[arg-type]
        valid_days=1,
        features={**base_features(f, ctx), **(features or {})},
    )


def mr_preconditions(f: pd.DataFrame, ctx: ScanContext) -> bool:
    """All mean-reversion strategies: close > 200 DMA and Nifty 50 > its 200 DMA."""
    x = f.iloc[-1]
    return bool(x.close > x.sma200) and ctx.market_above_200dma is True


TREND_PARAMS = {"swing_bars": 10, "stop_buffer_pct": 0.1, "atr_mult": 1.5,
                "target1_r": 2.0, "target2_r": 3.0, "entry_buffer_pct": 0.1}
MR_PARAMS = {"disaster_atr": 3.0, "time_stop_days": 10}


def mr_candidates(f: pd.DataFrame, sctx) -> pd.Series:
    """Vectorised `mr_preconditions` over the whole history (backtest pre-filter)."""
    return (f["close"] > f["sma200"]) & sctx.market_bull.astype(bool)


def high_252(f: pd.DataFrame) -> pd.Series:
    return f["high"].rolling(252, min_periods=1).max()
