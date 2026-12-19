"""9. Cumulative RSI(2) (Connors)."""

from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class CumulativeRSI(Strategy):
    number = 9
    key = "cumulative_rsi"
    name = "Cumulative RSI(2)"
    category = "mean_reversion"
    description = "Sum of the last two RSI(2) readings below 35: a two-day oversold pullback in an uptrend."
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "RSI(2) today + RSI(2) yesterday < 35",
        "Entry: next day's open",
        "Exit: RSI(2) closes above 65; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "max_cum_rsi": 35.0, "exit_rsi": 65.0}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        cum = float(f["rsi2"].iloc[-1] + f["rsi2"].iloc[-2])
        if not cum < self.params["max_cum_rsi"]:
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"Two-day cumulative RSI(2) = {cum:.1f} (below {self.params['max_cum_rsi']:g}) in an uptrend.",
            f"Exit when RSI(2) closes above {self.params['exit_rsi']:g}.",
            features={"cum_rsi2": round(cum, 1)},
        )

    def candidates(self, f, sctx):
        return mr_candidates(f, sctx) & (f.rsi2 + f.rsi2.shift(1) < self.params["max_cum_rsi"])

    def exit_signal(self, f):
        return f.rsi2 > self.params["exit_rsi"]
