"""6. Bollinger squeeze breakout."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal


class BollingerSqueeze(Strategy):
    number = 6
    key = "bollinger_squeeze"
    name = "Bollinger squeeze breakout"
    category = "trend"
    description = "Band width hits a 6-month low, then price closes above the upper band."
    rules = [
        "Bollinger(20, 2) band width at its lowest of the last 126 days within the last 10 days",
        "Today's close is above the upper band (yesterday's was not)",
        "Entry: buy-stop 0.1% above today's high; stop/targets per trend rules",
    ]
    default_params = {**TREND_PARAMS, "bb_period": 20, "bb_k": 2.0, "squeeze_lookback": 126,
                      "squeeze_recent_days": 10}
    min_bars = 160

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        bb = ind.bollinger(f["close"], p["bb_period"], p["bb_k"])
        bw = bb["bandwidth"]
        min_bw = ind.rolling_low(bw, p["squeeze_lookback"])
        squeezed = (bw <= min_bw).iloc[-p["squeeze_recent_days"] :].any()
        x, prev = f.iloc[-1], f.iloc[-2]
        if not squeezed or not (x.close > bb["upper"].iloc[-1] and prev.close <= bb["upper"].iloc[-2]):
            return None
        entry = x.high * (1 + p["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"Band width fell to a 6-month low ({bw.iloc[-p['squeeze_recent_days']:].min():.3f}) "
            f"and price closed above the upper band (₹{bb['upper'].iloc[-1]:.2f}).",
            features={"bandwidth": round(float(bw.iloc[-1]), 4)},
        )

    def candidates(self, f, sctx):
        up = ind.bollinger(f["close"], self.params["bb_period"], self.params["bb_k"])["upper"]
        return (f.close > up) & (f.close.shift(1) <= up.shift(1))
