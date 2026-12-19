"""7. Inside bar / NR7 breakout in an uptrend."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal


class InsideBarNR7(Strategy):
    number = 7
    key = "inside_bar_nr7"
    name = "Inside bar / NR7 breakout"
    category = "trend"
    description = "A quiet day (inside bar or narrowest range of 7 days) in an uptrend; buy above its high."
    rules = [
        "Uptrend: close above the 50 DMA and 50 DMA above the 200 DMA",
        "Today is an inside bar (range inside yesterday's) or NR7 (narrowest range of 7 days)",
        "Entry: buy-stop 0.1% above today's high",
        "Stop: tighter of today's low and 1.5× ATR; trend targets",
    ]
    default_params = {**TREND_PARAMS}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        x = f.iloc[-1]
        if not (x.close > x.sma50 > x.sma200):
            return None
        inside = bool(ind.inside_bar(f["high"], f["low"]).iloc[-1])
        nr7 = bool(ind.nr7(f["high"], f["low"]).iloc[-1])
        if not (inside or nr7):
            return None
        kind = " + ".join(k for k, v in (("inside bar", inside), ("NR7", nr7)) if v)
        entry = x.high * (1 + self.params["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"{kind.capitalize()} today (range ₹{x.low:.2f}–₹{x.high:.2f}) in an uptrend.",
            swing_level=float(x.low),
            features={"inside_bar": inside, "nr7": nr7},
        )

    def candidates(self, f, sctx):
        pattern = ind.inside_bar(f["high"], f["low"]) | ind.nr7(f["high"], f["low"])
        return (f.close > f.sma50) & (f.sma50 > f.sma200) & pattern.astype(bool)
