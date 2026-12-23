"""19. Liquidity sweep (trend).

Stop-losses collect just below an obvious low. In a sweep, price dips under that low, sets
those stops off and closes back above it the same day: the sellers are used up and the
uptrend resumes. Long only, like every swing strategy here (shorts can't be held overnight
in the cash market).
"""

from __future__ import annotations

import pandas as pd

from backend.strategies.base import Strategy
from backend.strategies.common import frame, trend_signal


class LiquiditySweep(Strategy):
    number = 19
    key = "liquidity_sweep"
    name = "Liquidity sweep"
    category = "trend"
    description = ("In an uptrend, price dips below an established 20-day low, taking out the "
                   "stops there, and closes back above it the same day.")
    rules = [
        "Close above the 200 DMA",
        "The lowest low of the previous 20 days was made at least 5 days ago",
        "Today trades below that low but closes back above it, in the upper half of the "
        "day's range",
        "Entry: buy-stop 0.1% above today's high",
        "Stop: 0.1% below today's low (the sweep), at most 3x ATR(14) from the entry",
        "Exit: book 50% at T1 (2R); trail the rest with the 20 EMA or exit at T2 (3R)",
    ]
    default_params = {"lookback": 20, "min_age": 5, "min_close_pos": 0.5,
                      "entry_buffer_pct": 0.1, "stop_buffer_pct": 0.1, "atr_mult": 3.0,
                      "target1_r": 2.0, "target2_r": 3.0}
    min_bars = 200

    def candidates(self, f, sctx):
        p = self.params
        n, age = int(p["lookback"]), int(p["min_age"])
        level = f.low.shift(1).rolling(n).min()
        recent = f.low.shift(1).rolling(age - 1).min()  # the low must be older than these
        pos = (f.close - f.low) / (f.high - f.low)
        return ((f.close > f.sma200) & (recent > level) & (f.low < level) & (f.close > level)
                & (pos >= p["min_close_pos"]))

    def scan(self, df, ctx):
        f = frame(df)
        p = self.params
        n = int(p["lookback"])
        if not bool(self.candidates(f.iloc[-(n + 2):], None).iloc[-1]):
            return None
        x = f.iloc[-1]
        lows = f.low.iloc[-n - 1:-1]
        level, when = float(lows.min()), pd.Timestamp(lows.idxmin())
        depth = (1 - float(x.low) / level) * 100
        sig = trend_signal(
            self, f, ctx, entry=float(x.high) * (1 + p["entry_buffer_pct"] / 100),
            swing_level=float(x.low),
            rationale=(f"Dipped to ₹{x.low:.2f}, {depth:.1f}% below the ₹{level:.2f} low of "
                       f"{when:%d %b}, and closed back above it at ₹{x.close:.2f}, in an "
                       f"uptrend (close {(x.close / x.sma200 - 1) * 100:+.1f}% vs 200 DMA)."),
            features={"swept_level": round(level, 2), "sweep_depth_pct": round(depth, 2)},
        )
        if sig:
            sig.exit_rule = (
                f"Stop just below the sweep low. Book 50% at T1 ({p['target1_r']:g}R); trail "
                f"the rest with the 20 EMA (exit on a close below it) or exit at T2 "
                f"({p['target2_r']:g}R).")
        return sig
