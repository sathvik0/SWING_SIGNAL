"""10. Double 7s (Connors)."""

from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class DoubleSevens(Strategy):
    number = 10
    key = "double_sevens"
    name = "Double 7s"
    category = "mean_reversion"
    description = "Close at a 7-day low in an uptrend; exit at a 7-day high close."
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "Today's close is the lowest close of the last 7 days",
        "Entry: next day's open",
        "Exit: close at a 7-day high; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "days": 7}
    min_bars = 200

    def scan(self, df, ctx):
        n = self.params["days"]
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        last = f["close"].iloc[-n:]
        if not f["close"].iloc[-1] <= last.min():
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"Closed at a {n}-day low (₹{f['close'].iloc[-1]:.2f}) in an uptrend.",
            f"Exit on a close at a {n}-day high.",
            target_estimate=float(last.max()),
        )

    def candidates(self, f, sctx):
        n = self.params["days"]
        return mr_candidates(f, sctx) & (f.close <= f.close.rolling(n).min())

    def exit_signal(self, f):
        return f.close >= f.close.rolling(self.params["days"]).max()
