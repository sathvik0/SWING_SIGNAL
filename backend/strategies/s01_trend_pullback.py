"""1. Trend pullback to the 20 EMA."""

from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal


class TrendPullback(Strategy):
    number = 1
    key = "trend_pullback"
    name = "Trend pullback to 20 EMA"
    category = "trend"
    description = "In an established uptrend, buy when price dips to the 20 EMA and holds it."
    rules = [
        "Close above the 50 and 200 DMA",
        "Today's low touches the 20 EMA and the close holds at or above it",
        "Entry: buy-stop 0.1% above today's high (next day only)",
        "Stop: tighter of the 10-day swing low and 1.5× ATR; T1 2R (book 50%), T2 3R or 20 EMA trail",
    ]
    default_params = {**TREND_PARAMS}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        x = f.iloc[-1]
        if not (x.close > x.sma50 and x.close > x.sma200):
            return None
        if not (x.low <= x.ema20 <= x.close):
            return None
        entry = x.high * (1 + self.params["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"Uptrend (close {x.close / x.sma200 - 1:+.1%} vs 200 DMA) pulled back to the "
            f"20 EMA (₹{x.ema20:.2f}) today and closed above it.",
            features={"ema20": round(float(x.ema20), 2)},
        )

    def candidates(self, f, sctx):
        return (f.close > f.sma50) & (f.close > f.sma200) & (f.low <= f.ema20) & (f.ema20 <= f.close)
