"""3. Volatility Contraction Pattern (Minervini).

Swing points are bars whose high (low) is the extreme of the 3 bars on each side, so a
swing point is only known 3 bars later; at T only swings up to T-3 are used.
"""

import numpy as np

from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, high_252, trend_signal


def swing_points(high, low, k=3):
    """Alternating [(pos, 'H'|'L', price)] using bars that have k bars on both sides."""
    pts = []
    n = len(high)
    for i in range(k, n - k):
        if high[i] == max(high[i - k : i + k + 1]):
            pts.append((i, "H", high[i]))
        elif low[i] == min(low[i - k : i + k + 1]):
            pts.append((i, "L", low[i]))
    # collapse runs of the same type, keeping the more extreme point
    out = []
    for p in pts:
        if out and out[-1][1] == p[1]:
            better = p[2] > out[-1][2] if p[1] == "H" else p[2] < out[-1][2]
            if better:
                out[-1] = p
        else:
            out.append(p)
    return out


class VCP(Strategy):
    number = 3
    key = "vcp"
    name = "VCP (volatility contraction)"
    category = "trend"
    description = (
        "Stage-2 uptrend with 2–4 successively shallower pullbacks and drying volume; "
        "buy the breakout above the last pivot high."
    )
    rules = [
        "Close above the 50 DMA, 50 DMA above the 200 DMA, within 25% of the 52-week high",
        "Last 2–4 pullbacks (swing high → swing low) in 90 days each shallower than the one before",
        "Final pullback no deeper than 10%; 10-day volume below 0.8× the 50-day average",
        "Pivot = last swing high, not yet exceeded; entry: buy-stop 0.1% above it",
        "Stop: tighter of the last swing low and 1.5× ATR; trend targets",
    ]
    default_params = {**TREND_PARAMS, "lookback": 90, "swing_k": 3, "min_contractions": 2,
                      "max_contractions": 4, "max_last_depth_pct": 10.0,
                      "max_volume_ratio": 0.8, "max_from_high_pct": 25.0}
    min_bars = 252

    def scan(self, df, ctx):
        p = self.params
        f = frame(df)
        x = f.iloc[-1]
        if not (x.close > x.sma50 > x.sma200):
            return None
        if x.close < f["high"].iloc[-252:].max() * (1 - p["max_from_high_pct"] / 100):
            return None
        w = f.iloc[-p["lookback"] :]
        pts = swing_points(w["high"].to_numpy(), w["low"].to_numpy(), p["swing_k"])
        legs = [(a, b) for a, b in zip(pts, pts[1:], strict=False) if a[1] == "H" and b[1] == "L"]
        legs = legs[-p["max_contractions"] :]
        if len(legs) < p["min_contractions"]:
            return None
        depths = [(h[2] - lo[2]) / h[2] * 100 for h, lo in legs]
        # keep the longest run of strictly shrinking pullbacks that ends at the latest one
        run = [depths[-1]]
        for d in reversed(depths[:-1]):
            if d > run[0]:
                run.insert(0, d)
            else:
                break
        if len(run) < p["min_contractions"] or run[-1] > p["max_last_depth_pct"]:
            return None
        pivot_pos, _, pivot = legs[-1][0]
        last_low = legs[-1][1][2]
        if w["high"].iloc[pivot_pos + 1 :].max() > pivot:  # already broke out
            return None
        vol10 = float(np.mean(w["volume"].iloc[-10:]))
        vol50 = float(np.mean(f["volume"].iloc[-60:-10]))
        if vol50 <= 0 or vol10 / vol50 > p["max_volume_ratio"]:
            return None
        entry = pivot * (1 + p["entry_buffer_pct"] / 100)
        return trend_signal(
            self, f, ctx, entry,
            f"{len(run)} contracting pullbacks ({' → '.join(f'{d:.0f}%' for d in run)}) with "
            f"volume at {vol10 / vol50:.2f}× normal; pivot ₹{pivot:.2f}.",
            swing_level=last_low,
            features={"contractions": len(run), "last_depth_pct": round(run[-1], 1),
                      "pivot": round(float(pivot), 2), "vcp_volume_ratio": round(vol10 / vol50, 2)},
        )

    def candidates(self, f, sctx):
        hi = high_252(f) * (1 - self.params["max_from_high_pct"] / 100)
        return (f.close > f.sma50) & (f.sma50 > f.sma200) & (f.close >= hi)
