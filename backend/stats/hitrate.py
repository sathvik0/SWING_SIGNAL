"""Historical hit rate: how often similar past signals of the same strategy worked.

Similarity = the same buckets of RSI(14), ATR%, volume ratio, distance from the 200 DMA,
and market regime. If fewer than `min_sample` past signals match, features are dropped one
at a time (volume ratio, RSI, ATR%, distance from 200 DMA; regime is always kept). If the
sample is still too small the hit rate is hidden.

Outcome: trend strategies = Target 1 reached before the stop; mean-reversion strategies
(whose exit is a rule, not a target) = trade closed with a profit after costs.
Only signals dated before the new signal are used.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

BINS: dict[str, tuple[list[float], list[str]]] = {
    "rsi14": ([-np.inf, 40, 60, np.inf], ["<40", "40-60", ">60"]),
    "atr_pct": ([-np.inf, 2, 3.5, np.inf], ["<2%", "2-3.5%", ">3.5%"]),
    "volume_ratio": ([-np.inf, 0.8, 1.5, np.inf], ["<0.8x", "0.8-1.5x", ">1.5x"]),
    "dist_200dma_pct": ([-np.inf, 5, 15, np.inf], ["<5%", "5-15%", ">15%"]),
}
DROP_ORDER = ["volume_ratio", "rsi14", "atr_pct", "dist_200dma_pct"]
LABELS = {"rsi14": "RSI(14)", "atr_pct": "ATR%", "volume_ratio": "volume ratio",
          "dist_200dma_pct": "distance from 200 DMA", "market_regime": "market regime"}


def bucket(name: str, value) -> str | None:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    edges, labels = BINS[name]
    for lo, hi, lab in zip(edges, edges[1:], labels, strict=False):
        if lo <= float(value) < hi:
            return lab
    return labels[-1]


def outcome_column(category: str, exit_kind: str) -> tuple[str, str]:
    if category == "trend" and exit_kind in ("trend", "darvas"):
        return "hit_t1", "reached Target 1 before the stop"
    return "win", "closed with a profit after costs"


def prepare(trades: pd.DataFrame) -> pd.DataFrame:
    """Add bucket columns to a backtest trade list (features column holds dicts)."""
    if trades.empty:
        return trades
    feats = pd.DataFrame(list(trades["features"]), index=trades.index)
    out = trades.copy()
    for name in BINS:
        col = feats[name] if name in feats else pd.Series(np.nan, index=trades.index)
        out["b_" + name] = [bucket(name, v) for v in col]
    out["b_market_regime"] = trades["regime"]
    out["signal_dt"] = pd.to_datetime(trades["signal_date"])
    return out


def hit_rate(
    prepared: pd.DataFrame, features: dict[str, Any], signal_date, category: str,
    exit_kind: str, min_sample: int = 50,
) -> dict[str, Any]:
    col, label = outcome_column(category, exit_kind)
    base = {"outcome": label, "hidden": True, "sample": 0, "rate": None, "matched_on": []}
    if prepared is None or prepared.empty:
        return {**base, "reason": "no backtest available"}
    past = prepared[prepared["signal_dt"] < pd.Timestamp(signal_date)]
    want = {n: bucket(n, features.get(n)) for n in BINS}
    want["market_regime"] = features.get("market_regime")
    keys = [k for k in ["market_regime", *reversed(DROP_ORDER)] if want.get(k) is not None]
    order = list(keys)
    while True:
        m = np.ones(len(past), dtype=bool)
        for k in order:
            m &= (past["b_" + k] == want[k]).to_numpy()
        n = int(m.sum())
        if n >= min_sample:
            return {"outcome": label, "hidden": False, "sample": n,
                    "rate": round(float(past.loc[m, col].mean()) * 100, 1),
                    "matched_on": [f"{LABELS[k]} {want[k]}" for k in order],
                    "avg_r": round(float(past.loc[m, "r"].mean()), 2)}
        droppable = [k for k in DROP_ORDER if k in order]
        if not droppable:
            return {**base, "sample": n,
                    "reason": f"only {n} similar past signals (need {min_sample})"}
        order.remove(droppable[0])
