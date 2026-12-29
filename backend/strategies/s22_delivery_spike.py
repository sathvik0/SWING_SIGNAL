"""22. Delivery spike (futures, long only)."""

from backend import indicators as ind
from backend.strategies.fno_base import FnoStrategy


class DeliverySpike(FnoStrategy):
    number = 22
    key = "delivery_spike"
    name = "Delivery spike"
    description = (
        "Far more of the day's shares than usual were taken home instead of being sold again "
        "the same day, and the price closed near its high. Buys only."
    )
    rules = [
        "F&O stocks only, using the list as it was on each day",
        "Delivery % at least 2x its average of the 20 days before",
        "Volume above the average of the 20 days before",
        "Close in the top 25% of the day's range",
        "Entry: the next session's open. Stop: 1.5x ATR(14) from the entry",
        "Delivery can't go over 100%, so a stock that averages above 50% can never qualify",
    ]
    default_params = {"min_deliv_x": 2.0, "min_volume_x": 1.0, "close_top_pct": 25.0}
    min_bars = 35
    lookback_bars = 35

    def signals(self, f):
        p = self.params
        near_high = ind.ibs(f["high"], f["low"], f["close"]) >= 1 - p["close_top_pct"] / 100
        return ((f["deliv_x"] >= p["min_deliv_x"]) & (f["vol_x"] > p["min_volume_x"])
                & near_high).astype(int)

    def explain(self, f, side):
        x = f.iloc[-1]
        return (f"{x.deliv_pct:.0f}% of the day's shares were delivered, {x.deliv_x:.1f}x normal, "
                f"on {x.vol_x:.1f}x normal volume, and it closed near the day's high.")
