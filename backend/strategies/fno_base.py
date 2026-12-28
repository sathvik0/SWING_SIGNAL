"""Base for the futures strategies (20 onwards): F&O stocks, long and short.

A subclass implements `signals(f)`: +1 (long), -1 (short) or 0 for every day, computed for
the whole history at once. It must be causal: day T may only use rows up to T. The daily
scan and the backtest both use it, so they cannot disagree.

`f` is the frame built by backend/data/fno_frame.py: share prices on today's share basis,
the usual indicators, plus

  oi_chg_pct   change in futures open interest over all expiries, like for like
  vol_x        volume vs the average of the 20 days before
  deliv_pct    delivered shares as % of traded; deliv_x = vs its prior 20-day average
"""

from __future__ import annotations

from abc import abstractmethod

import pandas as pd

from backend.core.config import FuturesConfig
from backend.strategies.base import ExitPlan, ScanContext, Signal, Strategy
from backend.strategies.common import base_features

DEFAULT_HOLD = "swing"


class FnoStrategy(Strategy):
    market = "futures"
    category = "trend"
    futures = FuturesConfig()  # replaced by the caller with the configured one

    @abstractmethod
    def signals(self, f: pd.DataFrame) -> pd.Series:
        """+1 / -1 / 0 per day."""

    @abstractmethod
    def explain(self, f: pd.DataFrame, side: int) -> str:
        """Why the last row of f is a signal, in plain words."""

    def exit_plan(self) -> ExitPlan:
        h = self.futures.holding[DEFAULT_HOLD]
        return ExitPlan(kind="futures", target1_r=h.target_r, target2_r=None, partial_pct=100,
                        trail=h.trail, time_stop_days=h.max_days, limit_target=True)

    def scan(self, df: pd.DataFrame, ctx: ScanContext) -> Signal | None:
        if len(df) < self.min_bars:
            return None
        side = int(self.signals(df).iloc[-1])
        return self.build_signal(df, ctx, side) if side else None

    def build_signal(self, f: pd.DataFrame, ctx: ScanContext, side: int) -> Signal | None:
        """Levels are worked out from the signal day's share price. The real entry is the
        next open, so they move with it."""
        x, c = f.iloc[-1], self.futures
        close = round(float(x.close), 2)
        if not 0 < c.stop_atr * float(x.atr14) < close:
            return None
        stop = round(close - side * c.stop_atr * float(x.atr14), 2)
        risk = abs(close - stop)
        h = c.holding[DEFAULT_HOLD]
        extra = {k: None if pd.isna(x.get(k)) else round(float(x[k]), 2)
                 for k in ("oi_chg_pct", "vol_x", "deliv_pct", "deliv_x")}
        return Signal(
            ticker=ctx.symbol, date=f.index[-1].date(), strategy=self.key,
            category=self.category, entry_trigger=close, stop=stop,
            target1=round(close + side * h.target_r * risk, 2) if h.target_r else None,
            target2=None,
            exit_rule=(f"Stop {c.stop_atr:g}x ATR from your entry. Target {h.target_r:g}x the "
                       f"risk. Out at the close of trading day {h.max_days} at the latest."),
            rationale=self.explain(f, side), entry_type="open",
            features={**base_features(f, ctx), **extra},
            direction="long" if side > 0 else "short",
        )
