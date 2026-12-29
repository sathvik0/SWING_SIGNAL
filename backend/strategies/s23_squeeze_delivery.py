"""23. Squeeze + delivery (futures, long only): strategy 20's buys with a delivery spike."""

from backend.strategies.s20_squeeze_oi import SqueezeOI


class SqueezeDelivery(SqueezeOI):
    number = 23
    key = "squeeze_delivery"
    name = "Squeeze + delivery"
    description = (
        "The buy signal of Squeeze + open interest, kept only when far more shares than usual "
        "were also taken for delivery. Very strict, so it fires rarely."
    )
    rules = [
        "Every buy rule of strategy 20, Squeeze + open interest",
        "Delivery % at least 2x its average of the 20 days before",
        "Entry: the next session's open. Stop: 1.5x ATR(14) from the entry",
    ]
    default_params = {**SqueezeOI.default_params, "min_deliv_x": 2.0}

    def signals(self, f):
        buys = super().signals(f) > 0
        return (buys & (f["deliv_x"] >= self.params["min_deliv_x"])).astype(int)

    def explain(self, f, side):
        x = f.iloc[-1]
        return (super().explain(f, side)
                + f" {x.deliv_pct:.0f}% of shares were delivered, {x.deliv_x:.1f}x normal.")
