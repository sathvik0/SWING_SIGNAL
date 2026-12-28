"""20. Squeeze + open interest (futures, long and short)."""

from backend import indicators as ind
from backend.strategies.fno_base import FnoStrategy


class SqueezeOI(FnoStrategy):
    number = 20
    key = "squeeze_oi"
    name = "Squeeze + open interest"
    description = (
        "A quiet stock breaks out of its Bollinger Bands on heavy volume while new futures "
        "positions are opened. Works both ways: buy a break up, sell short a break down."
    )
    rules = [
        "F&O stocks only, using the list as it was on each day",
        "Bollinger(20, 2) band width in the lowest 10% of its last 126 days on at least one of "
        "the 5 sessions before",
        "Buy: close above the upper band. Sell short: close below the lower band",
        "Volume at least 2x the average of the 20 days before",
        "Futures open interest, all expiries together, up at least 3% on the day",
        "Entry: the next session's open. Stop: 1.5x ATR(14) from the entry",
    ]
    default_params = {"bb_period": 20, "bb_k": 2.0, "squeeze_lookback": 126, "squeeze_pct": 10.0,
                      "squeeze_recent_days": 5, "min_volume_x": 2.0, "min_oi_chg_pct": 3.0}
    min_bars = 151  # 20 for the bands + 126 to rank them + 5 sessions
    lookback_bars = 151

    def _parts(self, f):
        p = self.params
        bb = ind.bollinger(f["close"], p["bb_period"], p["bb_k"])
        rank = ind.rolling_pct_rank(bb["bandwidth"], p["squeeze_lookback"])
        tight = (rank <= p["squeeze_pct"] / 100).astype(float)
        squeezed = tight.shift(1).rolling(p["squeeze_recent_days"], min_periods=1).max() > 0
        return bb, squeezed, rank

    def signals(self, f):
        p = self.params
        bb, squeezed, _ = self._parts(f)
        ok = squeezed & (f["vol_x"] >= p["min_volume_x"]) & (
            f["oi_chg_pct"] >= p["min_oi_chg_pct"])
        up, down = f["close"] > bb["upper"], f["close"] < bb["lower"]
        return (up & ok).astype(int) - (down & ok).astype(int)

    def explain(self, f, side):
        x, p = f.iloc[-1], self.params
        bb = self._parts(f)[0].iloc[-1]
        band = f"above the upper band (₹{bb['upper']:.2f})" if side > 0 else \
            f"below the lower band (₹{bb['lower']:.2f})"
        return (f"After a quiet spell (band width in the lowest {p['squeeze_pct']:g}% of six "
                f"months), it closed {band} on {x.vol_x:.1f}x normal volume, with futures open "
                f"interest up {x.oi_chg_pct:.1f}%.")
