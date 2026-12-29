"""21. Open interest buildup breakout (futures, long and short)."""

from backend.strategies.fno_base import FnoStrategy


class OIBreakout(FnoStrategy):
    number = 21
    key = "oi_breakout"
    name = "Open interest breakout"
    description = (
        "The price leaves its 20-day range while new futures positions are opened. Works both "
        "ways: buy a new high, sell short a new low."
    )
    rules = [
        "F&O stocks only, using the list as it was on each day",
        "Buy: price up at least 0.5% and close above the highest high of the 20 days before",
        "Sell short: price down at least 0.5% and close below the lowest low of the 20 days "
        "before",
        "Both: futures open interest, all expiries together, up at least 1% on the day",
        "Entry: the next session's open. Stop: 1.5x ATR(14) from the entry",
    ]
    default_params = {"range_days": 20, "min_price_chg_pct": 0.5, "min_oi_chg_pct": 1.0}
    min_bars = 35
    lookback_bars = 35

    def _range(self, f):
        n = self.params["range_days"]
        return (f["high"].shift(1).rolling(n, min_periods=n).max(),
                f["low"].shift(1).rolling(n, min_periods=n).min())

    def signals(self, f):
        p = self.params
        hi, lo = self._range(f)
        chg = f["close"].pct_change(fill_method=None) * 100
        oi = f["oi_chg_pct"] >= p["min_oi_chg_pct"]
        up = oi & (chg >= p["min_price_chg_pct"]) & (f["close"] > hi)
        down = oi & (chg <= -p["min_price_chg_pct"]) & (f["close"] < lo)
        return up.astype(int) - down.astype(int)

    def explain(self, f, side):
        hi, lo = self._range(f)
        chg = (f["close"].iloc[-1] / f["close"].iloc[-2] - 1) * 100
        n = self.params["range_days"]
        level = f"above its {n}-day high (₹{hi.iloc[-1]:.2f})" if side > 0 else \
            f"below its {n}-day low (₹{lo.iloc[-1]:.2f})"
        return (f"It closed {level}, {'up' if side > 0 else 'down'} {abs(chg):.1f}% on the day, "
                f"with futures open interest up {f['oi_chg_pct'].iloc[-1]:.1f}%.")
