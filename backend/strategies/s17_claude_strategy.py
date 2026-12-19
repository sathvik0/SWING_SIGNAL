"""17. Claude_Strategy: short, sharp pullbacks in strong, volatile leaders.

Designed from the backtests of strategies 1-16 (see docs/CLAUDE_STRATEGY.md):
- Mean reversion was the only family whose edge held up out of sample; trend breakouts
  faded after 2023.
- Across every mean-reversion strategy, results improved steadily the further the stock
  was above its 200 DMA, the more volatile it was (ATR%), and the stronger its 6-month
  relative strength. Quiet stocks (ATR < 2%) near their 200 DMA lost money.
So: buy a 2-3 day dip only in stocks that are already leaders in a strong uptrend, when
the market itself is healthy, and get out on the first bounce.

Thresholds were chosen on 2016-2023 only (54 variants, all profitable; the pick is from
the middle of the stable region, not the single best), then tested once on 2023-2026.
"""

from backend.strategies.base import Strategy
from backend.strategies.common import (
    MR_PARAMS,
    frame,
    mean_reversion_signal,
    mr_candidates,
    mr_preconditions,
)


class ClaudeStrategy(Strategy):
    number = 17
    key = "claude_strategy"
    name = "Claude_Strategy (leader pullback)"
    category = "mean_reversion"
    description = ("Buys a short, sharp dip in a stock that is already a leader: well above its "
                   "200 DMA, volatile, top-40% relative strength, in a healthy market. Exits on "
                   "the first bounce.")
    rules = [
        "Nifty 50 above its 200 DMA",
        "Close at least 15% above the 200 DMA, and 50 DMA above 200 DMA (established uptrend)",
        "6-month relative strength vs Nifty in the top 40% of the universe",
        "ATR(14) at least 3% of price (enough movement for the bounce to pay)",
        "Two-day cumulative RSI(2) below 20 (sharp short-term dip)",
        "Entry: next day's open",
        "Exit: first close above the 5 DMA; time stop 10 days; disaster stop 3× ATR",
    ]
    default_params = {**MR_PARAMS, "min_dist_200dma_pct": 15.0, "min_atr_pct": 3.0,
                      "min_rs6": 60.0, "max_cum_rsi": 20.0}
    min_bars = 200

    def _setup(self, f, rs6):
        p = self.params
        dist = (f.close / f.sma200 - 1) * 100
        atr_pct = f.atr14 / f.close * 100
        cum = f.rsi2 + f.rsi2.shift(1)
        return ((dist >= p["min_dist_200dma_pct"]) & (f.sma50 > f.sma200)
                & (atr_pct >= p["min_atr_pct"]) & (cum < p["max_cum_rsi"])
                & (rs6 >= p["min_rs6"]))

    def scan(self, df, ctx):
        f = frame(df)
        if not mr_preconditions(f, ctx) or ctx.rs_rank_6m is None:
            return None
        if not bool(self._setup(f.iloc[-2:], ctx.rs_rank_6m).iloc[-1]):
            return None
        x = f.iloc[-1]
        cum = float(f.rsi2.iloc[-1] + f.rsi2.iloc[-2])
        dist = (x.close / x.sma200 - 1) * 100
        return mean_reversion_signal(
            self, f, ctx,
            (f"Leader pullback: {dist:.0f}% above the 200 DMA, RS rank {ctx.rs_rank_6m:.0f}, "
             f"ATR {x.atr14 / x.close * 100:.1f}%, two-day RSI(2) {cum:.1f}."),
            "Exit on the first close above the 5 DMA.",
            features={"cum_rsi2": round(cum, 1)},
        )

    def candidates(self, f, sctx):
        return mr_candidates(f, sctx) & self._setup(f, sctx.rs_rank_6m)

    def exit_signal(self, f):
        return f.close > f.sma5
