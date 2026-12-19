"""5. RSI(2) below 10 in a long-term uptrend; exit on a close above the 5 DMA."""

from backend.strategies.base import ExitPlan, Strategy
from backend.strategies.common import MR_PARAMS, frame, mean_reversion_signal


class RSI2Trend(Strategy):
    number = 5
    key = "rsi2_trend"
    name = "RSI(2) < 10 above 200 DMA"
    category = "trend"
    description = (
        "Short-term oversold dip (RSI(2) < 10) in a stock above its 200 DMA. Grouped with trend "
        "strategies in the brief, but it trades like mean reversion: exit on strength."
    )
    rules = [
        "Close above the 200 DMA",
        "RSI(2) below 10",
        "Entry: next day's open",
        "Exit: first close above the 5 DMA; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "max_rsi2": 10.0}
    min_bars = 200

    def exit_plan(self):
        return ExitPlan(kind="rule", target1_r=None, target2_r=None, partial_pct=0, trail=None,
                        time_stop_days=self.params["time_stop_days"],
                        disaster_stop_atr=self.params["disaster_atr"])

    def scan(self, df, ctx):
        f = frame(df)
        x = f.iloc[-1]
        if not (x.close > x.sma200 and x.rsi2 < self.params["max_rsi2"]):
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"RSI(2) {x.rsi2:.1f} while {x.close / x.sma200 - 1:+.1%} above the 200 DMA.",
            "Exit on the first close above the 5 DMA.",
            target_estimate=x.sma5,
        )

    def candidates(self, f, sctx):
        return (f.close > f.sma200) & (f.rsi2 < self.params["max_rsi2"])

    def exit_signal(self, f):
        return f.close > f.sma5
