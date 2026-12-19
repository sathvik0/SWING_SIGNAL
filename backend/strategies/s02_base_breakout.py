"""2. Base breakout: close above a 4-8 week range high on strong volume."""

from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal


class BaseBreakout(Strategy):
    number = 2
    key = "base_breakout"
    name = "Base breakout on volume"
    category = "trend"
    description = "Close above the high of a 4–8 week sideways base with at least 1.5× average volume."
    rules = [
        "Base = the previous 30 trading days (about 6 weeks), no deeper than 15% high-to-low",
        "Today's close is above the base high (yesterday's close was not)",
        "Volume ≥ 1.5× the prior 50-day average",
        "Entry: buy-stop 0.1% above today's high; stop/targets per trend rules",
    ]
    default_params = {**TREND_PARAMS, "base_bars": 30, "max_base_depth_pct": 15.0,
                      "min_volume_ratio": 1.5}
    min_bars = 60

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        base = f.iloc[-p["base_bars"] - 1 : -1]
        hi, lo = float(base["high"].max()), float(base["low"].min())
        depth = (hi - lo) / hi * 100
        x, prev = f.iloc[-1], f.iloc[-2]
        if depth > p["max_base_depth_pct"] or not (x.close > hi >= prev.close):
            return None
        if not x.vol_ratio >= p["min_volume_ratio"]:
            return None
        entry = x.high * (1 + p["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"Closed above a {p['base_bars']}-day base high of ₹{hi:.2f} ({depth:.1f}% deep) "
            f"on {x.vol_ratio:.1f}× average volume.",
            swing_level=lo if lo > x.close * 0.85 else None,
            features={"base_high": round(hi, 2), "base_depth_pct": round(depth, 1)},
        )

    def candidates(self, f, sctx):
        p = self.params
        hi = f["high"].shift(1).rolling(p["base_bars"]).max()
        return (f.close > hi) & (f.close.shift(1) <= hi) & (f.vol_ratio >= p["min_volume_ratio"])
