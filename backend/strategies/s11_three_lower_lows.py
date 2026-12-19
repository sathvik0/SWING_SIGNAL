"""11. Three consecutive lower highs and lower lows."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class ThreeLowerLows(Strategy):
    number = 11
    key = "three_lower_lows"
    name = "3 lower highs & lows"
    category = "mean_reversion"
    description = "Three straight days of lower highs and lower lows in an uptrend."
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "Each of the last 3 days made a lower high AND a lower low than the day before",
        "Entry: next day's open",
        "Exit: first up close or a close above the 5 DMA; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "days": 3}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        down = (f["high"] < f["high"].shift(1)) & (f["low"] < f["low"].shift(1))
        run = int(ind.consecutive(down).iloc[-1])
        if run < self.params["days"]:
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"{run} consecutive days of lower highs and lower lows in an uptrend.",
            "Exit on the first up close or a close above the 5 DMA.",
            target_estimate=float(f["sma5"].iloc[-1]),
            features={"down_days": run},
        )

    def candidates(self, f, sctx):
        down = (f["high"] < f["high"].shift(1)) & (f["low"] < f["low"].shift(1))
        return mr_candidates(f, sctx) & (ind.consecutive(down) >= self.params["days"])

    def exit_signal(self, f):
        return (f.close > f.close.shift(1)) | (f.close > f.sma5)
