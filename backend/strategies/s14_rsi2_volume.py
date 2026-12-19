"""14. RSI(2) below 5 on a volume spike."""

from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class RSI2Volume(Strategy):
    number = 14
    key = "rsi2_volume"
    name = "RSI(2) < 5 on 2× volume"
    category = "mean_reversion"
    description = "Capitulation-style selloff (RSI(2) < 5, volume above 2× average) in an uptrend."
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "RSI(2) below 5 and volume above 2× the prior 50-day average",
        "Entry: next day's open",
        "Exit: first close above the 5 DMA; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "max_rsi2": 5.0, "min_volume_ratio": 2.0}
    min_bars = 200

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        x = f.iloc[-1]
        if not (x.rsi2 < p["max_rsi2"] and x.vol_ratio > p["min_volume_ratio"]):
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"RSI(2) {x.rsi2:.1f} on {x.vol_ratio:.1f}× average volume in an uptrend.",
            "Exit on the first close above the 5 DMA.",
            target_estimate=float(x.sma5),
        )

    def candidates(self, f, sctx):
        p = self.params
        return mr_candidates(f, sctx) & (f.rsi2 < p["max_rsi2"]) & (f.vol_ratio > p["min_volume_ratio"])

    def exit_signal(self, f):
        return f.close > f.sma5
