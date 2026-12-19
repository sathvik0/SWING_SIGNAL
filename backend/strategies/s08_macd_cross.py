"""8. MACD bullish cross above the 200 DMA."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal


class MACDCross(Strategy):
    number = 8
    key = "macd_cross"
    name = "MACD bullish cross"
    category = "trend"
    description = "MACD(12, 26, 9) line crosses above its signal line while price is above the 200 DMA."
    rules = [
        "Close above the 200 DMA",
        "MACD line crosses above the signal line today",
        "Entry: buy-stop 0.1% above today's high; stop/targets per trend rules",
    ]
    default_params = {**TREND_PARAMS}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        m = ind.macd(f["close"])
        x = f.iloc[-1]
        crossed = m["macd"].iloc[-1] > m["signal"].iloc[-1] and m["macd"].iloc[-2] <= m["signal"].iloc[-2]
        if not (x.close > x.sma200 and crossed):
            return None
        entry = x.high * (1 + self.params["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"MACD crossed above its signal line ({m['macd'].iloc[-1]:.2f} vs "
            f"{m['signal'].iloc[-1]:.2f}); MACD is {'above' if m['macd'].iloc[-1] > 0 else 'below'} zero.",
            features={"macd": round(float(m["macd"].iloc[-1]), 3),
                      "macd_above_zero": bool(m["macd"].iloc[-1] > 0)},
        )

    def candidates(self, f, sctx):
        m = ind.macd(f["close"])
        d = m["macd"] - m["signal"]
        return (f.close > f.sma200) & (d > 0) & (d.shift(1) <= 0)
