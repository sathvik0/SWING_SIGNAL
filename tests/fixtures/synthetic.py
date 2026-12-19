"""Synthetic OHLCV builders with known properties, shared by all tests."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd


def bdays(n: int, start: str = "2020-01-01") -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=n, name="date")


def ohlcv_from_closes(
    closes: Sequence[float],
    start: str = "2020-01-01",
    spread: float = 0.01,
    volume: float | Sequence[float] = 1_000_000,
) -> pd.DataFrame:
    """Bars whose open = previous close, high/low = max/min(open, close) -/+ spread."""
    c = np.asarray(closes, dtype=float)
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) * (1 + spread)
    lo = np.minimum(o, c) * (1 - spread)
    v = np.broadcast_to(np.asarray(volume, dtype=float), c.shape).copy()
    return pd.DataFrame(
        {"open": o, "high": h, "low": lo, "close": c, "adj_close": c, "volume": v},
        index=bdays(len(c), start),
    )


def random_walk(n: int = 600, seed: int = 0, start_price: float = 100.0,
                drift: float = 0.0003, vol: float = 0.015) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    close = start_price * np.exp(np.cumsum(rets))
    open_ = close * np.exp(rng.normal(0, vol / 3, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    volume = rng.integers(200_000, 2_000_000, n).astype(float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "adj_close": close,
         "volume": volume},
        index=bdays(n),
    )
