"""12. Bollinger %b below zero."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class BollingerPctB(Strategy):
    number = 12
    key = "bollinger_pctb"
    name = "Bollinger %b < 0"
    category = "mean_reversion"
    description = "Close below the lower Bollinger band in an uptrend; exit at the middle band."
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "Bollinger(20, 2) %b below 0 (close under the lower band)",
        "Entry: next day's open",
        "Exit: close at or above the middle band (20 SMA); time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "bb_period": 20, "bb_k": 2.0}
    min_bars = 200

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        bb = ind.bollinger(f["close"], p["bb_period"], p["bb_k"])
        pb = float(bb["pct_b"].iloc[-1])
        if not pb < 0:
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"Closed below the lower Bollinger band (%b {pb:.2f}) in an uptrend.",
            "Exit on a close at or above the middle band.",
            target_estimate=float(bb["mid"].iloc[-1]),
            features={"pct_b": round(pb, 3)},
        )

    def candidates(self, f, sctx):
        bb = ind.bollinger(f["close"], self.params["bb_period"], self.params["bb_k"])
        return mr_candidates(f, sctx) & (bb["pct_b"] < 0)

    def exit_signal(self, f):
        bb = ind.bollinger(f["close"], self.params["bb_period"], self.params["bb_k"])
        return f.close >= bb["mid"]
