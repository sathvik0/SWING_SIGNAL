"""16. Darvas Box (Nicolas Darvas, "How I Made $2,000,000 in the Stock Market").

A stock making new highs pauses and builds a "box":
  * box top    = a high that is not exceeded for `confirm_days` (3) following days
  * box bottom = the lowest low after the top, not undercut for `confirm_days` days
Once both edges are confirmed, a buy-stop sits just above the top. The initial stop
goes just below the bottom. After entry, each new higher box raises the stop to that
box's bottom (Darvas's trailing method).

Computed on bars up to T only. The box top is the highest high of the last
`box_window` bars, so no bar after it has traded above it (the box is still intact,
i.e. not yet broken out), and the bottom is the lowest low after the top, so no later
bar has undercut it (the box has not failed).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend import indicators as ind
from backend.strategies.base import ExitPlan, ScanContext, Signal, Strategy


class DarvasBox(Strategy):
    number = 16
    key = "darvas_box"
    name = "Darvas Box breakout"
    category = "trend"
    description = (
        "Stock near its 52-week high consolidates in a tight box whose top and bottom have "
        "each held for 3 days. Buy a breakout above the box top; stop below the box bottom; "
        "trail the stop to the bottom of each new, higher box."
    )
    rules = [
        "Box top = highest high of the last 60 bars, not exceeded for at least 3 days",
        "Box bottom = lowest low after the top, not undercut for at least 3 days",
        "Box top within 3% of the 52-week high; close above the 200 DMA",
        "Box depth between 3% and 15% of the top",
        "Entry: buy-stop 0.1% above the box top (valid next day; re-issued while the box holds)",
        "Stop: 0.1% below the box bottom",
        "Exits: book 50% at 2R; trail the rest to each new box bottom, or exit at 3R",
    ]
    default_params = {
        "box_window": 60,
        "confirm_days": 3,
        "near_high_pct": 3.0,
        "high_lookback": 252,
        "min_depth_pct": 3.0,
        "max_depth_pct": 15.0,
        "entry_buffer_pct": 0.1,
        "stop_buffer_pct": 0.1,
        "require_above_200dma": True,
        "max_volume_dryup": None,  # e.g. 1.0 = in-box volume must not exceed the 50d average
        "stop_mode": "box_bottom",  # or "tighter_atr": max(box stop, entry - atr_mult * ATR)
        "atr_mult": 1.5,
        "target1_r": 2.0,
        "target2_r": 3.0,
    }
    min_bars = 252
    lookback_bars = 252

    def exit_plan(self) -> ExitPlan:
        return ExitPlan(
            kind="darvas",
            target1_r=self.params["target1_r"],
            target2_r=self.params["target2_r"],
            partial_pct=50.0,
            trail="darvas_box",
        )

    # ------------------------------------------------------------------ box
    def find_box(self, df: pd.DataFrame) -> dict | None:
        """Return the confirmed, intact box as of the last bar, or None."""
        p = self.params
        w = df.iloc[-p["box_window"] :]
        n, k = len(w), p["confirm_days"]
        highs, lows = w["high"].to_numpy(), w["low"].to_numpy()

        top_pos = int(np.argmax(highs))  # first occurrence; nothing after it is higher
        if top_pos == 0:  # the top may lie before the window: no well-defined box
            return None
        if (n - 1) - top_pos < k + 1:  # top held k days and leaves room for a bottom
            return None
        after = lows[top_pos + 1 :]
        bottom_pos = top_pos + 1 + int(np.argmin(after))
        if (n - 1) - bottom_pos < k:  # bottom not yet held k days
            return None
        top, bottom = float(highs[top_pos]), float(lows[bottom_pos])
        return {
            "top": top,
            "bottom": bottom,
            "top_date": w.index[top_pos],
            "bottom_date": w.index[bottom_pos],
            "bars": n - top_pos,
            "top_held": (n - 1) - top_pos,
            "bottom_held": (n - 1) - bottom_pos,
            "depth_pct": (top - bottom) / top * 100,
            "start_pos": len(df) - n + top_pos,
        }

    # ----------------------------------------------------------------- scan
    def scan(self, df: pd.DataFrame, ctx: ScanContext) -> Signal | None:
        p = self.params
        if len(df) < max(self.min_bars, p["high_lookback"]):
            return None
        box = self.find_box(df)
        if box is None:
            return None
        if not p["min_depth_pct"] <= box["depth_pct"] <= p["max_depth_pct"]:
            return None

        c = df["close"]
        close = float(c.iloc[-1])
        hi52 = float(df["high"].iloc[-p["high_lookback"] :].max())
        from_high = (box["top"] / hi52 - 1) * 100
        if from_high < -p["near_high_pct"]:
            return None
        sma200 = float(c.iloc[-200:].mean())
        if p["require_above_200dma"] and close <= sma200:
            return None

        vol_avg50 = ind.volume_avg(df["volume"], 50).iloc[box["start_pos"]]
        in_box_vol = float(df["volume"].iloc[box["start_pos"] :].mean())
        dryup = in_box_vol / vol_avg50 if vol_avg50 and not np.isnan(vol_avg50) else None
        if p["max_volume_dryup"] is not None and (dryup is None or dryup > p["max_volume_dryup"]):
            return None

        entry = round(box["top"] * (1 + p["entry_buffer_pct"] / 100), 2)
        stop = round(box["bottom"] * (1 - p["stop_buffer_pct"] / 100), 2)
        atr14 = float(ind.atr(df["high"], df["low"], c, 14).iloc[-1])
        if p["stop_mode"] == "tighter_atr":
            stop = round(max(stop, entry - p["atr_mult"] * atr14), 2)
        risk = entry - stop
        if risk <= 0:
            return None
        t1 = round(entry + p["target1_r"] * risk, 2)
        t2 = round(entry + p["target2_r"] * risk, 2)

        regime = ctx.market_above_200dma
        features = {
            "box_top": round(box["top"], 2),
            "box_bottom": round(box["bottom"], 2),
            "box_top_date": box["top_date"].date().isoformat(),
            "box_bottom_date": box["bottom_date"].date().isoformat(),
            "box_bars": box["bars"],
            "box_depth_pct": round(box["depth_pct"], 2),
            "volume_dryup": round(float(dryup), 2) if dryup is not None else None,
            "pct_to_trigger": round((entry / close - 1) * 100, 2),
            "pct_from_52w_high": round(from_high, 2),
            "rsi14": round(float(ind.rsi(c, 14).iloc[-1]), 1),
            "atr_pct": round(atr14 / close * 100, 2),
            "dist_200dma_pct": round((close / sma200 - 1) * 100, 1),
            "volume_ratio": round(float(ind.volume_ratio(df["volume"], 50).iloc[-1]), 2),
            "market_regime": None if regime is None else ("bull" if regime else "bear"),
        }
        where = (
            "at the 52-week high" if from_high > -0.05
            else f"{abs(from_high):.1f}% below the 52-week high"
        )
        rationale = (
            f"Darvas box ₹{box['bottom']:.2f}–₹{box['top']:.2f} ({box['depth_pct']:.1f}% deep, "
            f"{box['bars']} bars) with the top {where}. Top has held "
            f"{box['top_held']} days and bottom {box['bottom_held']} days; close is "
            f"{features['pct_to_trigger']:.1f}% below the trigger."
        )
        if dryup is not None and dryup < 0.8:
            rationale += f" Volume has dried up inside the box ({dryup:.2f}× the 50-day average)."
        return Signal(
            ticker=ctx.symbol,
            date=df.index[-1].date(),
            strategy=self.key,
            category=self.category,
            entry_trigger=entry,
            stop=stop,
            target1=t1,
            target2=t2,
            exit_rule=(
                f"Book 50% at T1 ({p['target1_r']:g}R). Trail the rest to the bottom of each new "
                f"higher box, or exit at T2 ({p['target2_r']:g}R). Initial stop below box bottom."
            ),
            rationale=rationale,
            entry_type="stop",
            valid_days=1,
            features=features,
        )

    # ------------------------------------------------------------ backtest
    def candidates(self, f, sctx):
        p = self.params
        k = p["confirm_days"] + 1  # the top must lie at least k bars back
        hi60 = f["high"].rolling(p["box_window"]).max()
        held = f["high"].shift(k).rolling(p["box_window"] - k).max() >= hi60
        near = f["close"] >= f["high"].rolling(p["high_lookback"]).max() * (
            1 - (p["near_high_pct"] + p["max_depth_pct"]) / 100)
        c = held & near
        if p["require_above_200dma"]:
            c &= f["close"] > f["close"].rolling(200).mean()
        return c

    def trail_stop(self, f, stop, entry):
        """Raise the stop to the bottom of a new, higher box (classic Darvas trailing)."""
        box = self.find_box(f)
        if box is None or box["top"] <= entry:
            return None
        new = round(box["bottom"] * (1 - self.params["stop_buffer_pct"] / 100), 2)
        return new if new > stop else None
