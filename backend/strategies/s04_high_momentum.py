"""4. 52-week-high momentum with top-quintile relative strength."""

from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, high_252, trend_signal


class HighMomentum(Strategy):
    number = 4
    key = "high_momentum"
    name = "52-week-high momentum"
    category = "trend"
    description = (
        "Stocks within 5% of their 52-week high that rank in the top 20% of the universe for "
        "relative strength vs Nifty 50 over both 3 and 6 months."
    )
    rules = [
        "Close within 5% of the 52-week high",
        "Relative strength vs Nifty 50 in the top 20% of the universe over 3 AND 6 months",
        "Close above the 50 DMA",
        "Entry: buy-stop 0.1% above today's high; stop/targets per trend rules",
    ]
    default_params = {**TREND_PARAMS, "max_from_high_pct": 5.0, "min_rs_rank": 80.0}
    min_bars = 252

    def scan(self, df, ctx):
        p = self.params
        if ctx.rs_rank_3m is None or ctx.rs_rank_6m is None:
            return None
        if min(ctx.rs_rank_3m, ctx.rs_rank_6m) < p["min_rs_rank"]:
            return None
        f = frame(df)
        x = f.iloc[-1]
        hi52 = float(f["high"].iloc[-252:].max())
        from_high = (x.close / hi52 - 1) * 100
        if from_high < -p["max_from_high_pct"] or not x.close > x.sma50:
            return None
        entry = x.high * (1 + p["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"{abs(from_high):.1f}% below the 52-week high; RS rank {ctx.rs_rank_3m:.0f} (3M) and "
            f"{ctx.rs_rank_6m:.0f} (6M) out of 100.",
            features={"pct_from_52w_high": round(from_high, 1), "rs_rank_3m": ctx.rs_rank_3m,
                      "rs_rank_6m": ctx.rs_rank_6m},
        )

    def candidates(self, f, sctx):
        p = self.params
        hi = high_252(f) * (1 - p["max_from_high_pct"] / 100)
        rs = (sctx.rs_rank_3m >= p["min_rs_rank"]) & (sctx.rs_rank_6m >= p["min_rs_rank"])
        return rs & (f.close > f.sma50) & (f.close >= hi)
