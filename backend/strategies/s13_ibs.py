"""13. Internal Bar Strength below 0.2 on liquid large caps."""

from backend import indicators as ind
from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class LowIBS(Strategy):
    number = 13
    key = "ibs"
    name = "IBS < 0.2 (large caps)"
    category = "mean_reversion"
    description = "Close near the day's low (IBS < 0.2) in a liquid large cap; a 1–3 day bounce trade."
    rules = [
        "Nifty 100 member, or 20-day average turnover ≥ ₹50 Cr",
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "IBS = (close − low) / (high − low) below 0.2",
        "Entry: next day's open",
        "Exit: IBS closes above 0.8, or after 3 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "time_stop_days": 3, "max_ibs": 0.2, "exit_ibs": 0.8,
                      "large_cap_universe": "nifty100", "min_turnover_cr": 50.0}
    min_bars = 200

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        turnover = float(ind.turnover_avg(f["close"], f["volume"], 20).iloc[-1])
        if p["large_cap_universe"] not in ctx.universes and turnover < p["min_turnover_cr"] * 1e7:
            return None
        if not mr_preconditions(f, ctx):
            return None
        x = f.iloc[-1]
        ibs = float(ind.ibs(f["high"], f["low"], f["close"]).iloc[-1])
        if not ibs < p["max_ibs"]:
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"Closed in the bottom {ibs:.0%} of today's range (₹{x.low:.2f}–₹{x.high:.2f}).",
            f"Exit when IBS closes above {p['exit_ibs']:g}.",
            features={"ibs": round(ibs, 3), "turnover_cr": round(turnover / 1e7, 1)},
        )

    def candidates(self, f, sctx):
        return mr_candidates(f, sctx) & (ind.ibs(f["high"], f["low"], f["close"]) < self.params["max_ibs"])

    def exit_signal(self, f):
        return ind.ibs(f["high"], f["low"], f["close"]) > self.params["exit_ibs"]
