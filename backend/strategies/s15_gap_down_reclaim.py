"""15. Gap down of more than 2% that reclaims the open."""

from backend.strategies.base import ExitPlan, Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class GapDownReclaim(Strategy):
    number = 15
    key = "gap_down_reclaim"
    name = "Gap-down reclaim"
    category = "mean_reversion"
    description = (
        "Opens more than 2% below yesterday's close, then trades back above the open by the "
        "close; target is yesterday's close (the gap fill)."
    )
    rules = [
        "Close above the 200 DMA; Nifty 50 above its 200 DMA",
        "Open at least 2% below yesterday's close; close above today's open",
        "Close still below yesterday's close (gap not yet filled)",
        "Entry: at today's close (the signal is the intraday reclaim)",
        "Target: yesterday's close; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "min_gap_pct": 2.0}
    min_bars = 200

    def scan(self, df, ctx):
        f = frame(df)
        if not mr_preconditions(f, ctx):
            return None
        x, prev = f.iloc[-1], f.iloc[-2]
        gap = (x.open / prev.close - 1) * 100
        if not (gap <= -self.params["min_gap_pct"] and x.open < x.close < prev.close):
            return None
        return mean_reversion_signal(
            self, f, ctx,
            f"Gapped down {gap:.1f}% to ₹{x.open:.2f} and closed back above the open at "
            f"₹{x.close:.2f}; the gap to ₹{prev.close:.2f} is still open.",
            f"Exit at yesterday's close (₹{prev.close:.2f}, the gap fill).",
            target_estimate=float(prev.close),
            entry_type="close",
            features={"gap_pct": round(gap, 2)},
        )

    def exit_plan(self):
        return ExitPlan(kind="gap_fill", target1_r=None, target2_r=None, partial_pct=0, trail=None,
                        time_stop_days=self.params["time_stop_days"],
                        disaster_stop_atr=self.params["disaster_atr"], limit_target=True)

    def candidates(self, f, sctx):
        prev = f.close.shift(1)
        gap = (f.open / prev - 1) * 100
        return (mr_candidates(f, sctx) & (gap <= -self.params["min_gap_pct"])
                & (f.open < f.close) & (f.close < prev))
