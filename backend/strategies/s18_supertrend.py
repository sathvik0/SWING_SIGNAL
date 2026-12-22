"""18. Supertrend flip (trend).

Supertrend(10, 3) is an ATR band that sits below price in an uptrend and above it in a
downtrend; it flips when the close crosses it. A flip to "up" while the stock is above its
200 DMA is the entry signal, and the Supertrend line itself is the stop: it only ever
rises during the uptrend, so the stop trails automatically until the trend flips back.
"""

from __future__ import annotations

import pandas as pd

from backend import indicators as ind
from backend.strategies.base import ExitPlan, Signal, Strategy
from backend.strategies.common import base_features, frame


class SupertrendFlip(Strategy):
    number = 18
    key = "supertrend"
    name = "Supertrend flip"
    category = "trend"
    description = ("Supertrend(10, 3) turns up while the stock is above its 200 DMA; the "
                   "Supertrend line is the stop and trails the trend.")
    rules = [
        "Close above the 200 DMA",
        "Supertrend(10, 3) flips from down to up today (close crosses above the band)",
        "Entry: buy-stop 0.1% above today's high",
        "Stop: just below the Supertrend line; it is raised every day with the line",
        "Exit: book 50% at T1 (2R); the rest stays until the trailing Supertrend stop is hit",
    ]
    default_params = {"atr_period": 10, "multiplier": 3.0, "entry_buffer_pct": 0.1,
                      "stop_buffer_pct": 0.1, "target1_r": 2.0, "max_risk_pct": 15.0}
    min_bars = 200

    def _st(self, f: pd.DataFrame) -> pd.DataFrame:
        """Supertrend for frame `f`. Each value depends only on earlier bars, so a series
        computed on a longer history with the same first bar gives identical values; the
        last one is cached so the backtest's daily trailing-stop lookups stay O(1)."""
        key = (f.index[0], float(f.close.iloc[0]))
        cached = getattr(self, "_st_cache", None)
        last = f.index[-1]
        if (cached is not None and cached[0] == key and last in cached[1].index
                and cached[2].loc[last] == f.close.iloc[-1]):
            return cached[1].loc[:last]
        p = self.params
        st = ind.supertrend(f.high, f.low, f.close, int(p["atr_period"]), float(p["multiplier"]))
        self._st_cache = (key, st, f.close)
        return st

    def exit_plan(self) -> ExitPlan:
        return ExitPlan(kind="trend", target1_r=self.params["target1_r"], target2_r=None,
                        partial_pct=50.0, trail="supertrend")

    def scan(self, df, ctx):
        f = frame(df)
        x = f.iloc[-1]
        if not x.close > x.sma200:
            return None
        st = self._st(f)
        if not (st.direction.iloc[-1] == 1 and st.direction.iloc[-2] == -1):
            return None
        p = self.params
        entry = round(float(x.high) * (1 + p["entry_buffer_pct"] / 100), 2)
        line = float(st.line.iloc[-1])
        stop = round(line * (1 - p["stop_buffer_pct"] / 100), 2)
        risk = entry - stop
        if not 0 < risk <= entry * p["max_risk_pct"] / 100:
            return None
        t1 = round(entry + p["target1_r"] * risk, 2)
        return Signal(
            ticker=ctx.symbol, date=f.index[-1].date(), strategy=self.key,
            category=self.category, entry_trigger=entry, stop=stop, target1=t1, target2=None,
            exit_rule=(f"Book 50% at T1 ({p['target1_r']:g}R). Trail the stop with the "
                       f"Supertrend line (it only rises in an uptrend); exit the rest when it "
                       f"is hit, i.e. when the trend flips down."),
            rationale=(f"Supertrend({int(p['atr_period'])}, {p['multiplier']:g}) flipped up: "
                       f"close ₹{x.close:.2f} crossed above the band; the new support line is "
                       f"₹{line:.2f} ({(x.close / line - 1) * 100:.1f}% below)."),
            entry_type="stop", valid_days=1,
            features={**base_features(f, ctx), "supertrend": round(line, 2),
                      "pct_above_supertrend": round((x.close / line - 1) * 100, 2)},
        )

    def candidates(self, f, sctx):
        st = self._st(f)
        return (f.close > f.sma200) & (st.direction == 1) & (st.direction.shift(1) == -1)

    def trail_stop(self, f, stop, entry):
        """Raise the stop to just below today's Supertrend line while the trend is up."""
        st = self._st(f)
        if st.direction.iloc[-1] != 1:
            return None
        new = round(float(st.line.iloc[-1]) * (1 - self.params["stop_buffer_pct"] / 100), 2)
        return new if new > stop else None
