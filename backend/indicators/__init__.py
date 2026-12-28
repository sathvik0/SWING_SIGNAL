"""Shared technical indicators.

All functions are pure and *causal*: the value on bar t depends only on bars <= t.
(tests/test_indicators.py checks this for every function.) Inputs are pandas Series
aligned on a DatetimeIndex; outputs keep that index. Warm-up bars are NaN.

Smoothing conventions follow TradingView, so values can be checked against a chart:
  - EMA: alpha = 2/(n+1), seeded with the SMA of the first n values
  - RSI / ATR: Wilder's smoothing (RMA, alpha = 1/n) seeded with an SMA
  - Bollinger: population standard deviation (ddof=0)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = [
    "sma", "ema", "rma", "rsi", "cumulative_rsi", "true_range", "atr", "atr_pct", "macd",
    "bollinger", "ibs", "volume_avg", "volume_ratio", "turnover_avg", "rolling_high",
    "rolling_low", "pct_from", "rate_of_change", "relative_strength", "percentile_rank",
    "inside_bar", "nr", "nr7", "swing_low", "gap_pct", "consecutive", "is_at_rolling_low",
    "is_at_rolling_high", "above_ma", "add_standard_indicators",
]


def _check_n(n: int) -> None:
    if n < 1:
        raise ValueError(f"period must be >= 1, got {n}")


# ------------------------------------------------------------------ averages
def sma(s: pd.Series, n: int) -> pd.Series:
    _check_n(n)
    return s.rolling(n, min_periods=n).mean()


def _seeded_ewm(s: pd.Series, n: int, alpha: float) -> pd.Series:
    """Exponential smoothing seeded with the SMA of the first n valid values."""
    _check_n(n)
    out = pd.Series(np.nan, index=s.index, dtype="float64")
    valid = s.dropna()
    if len(valid) < n:
        return out
    seed_pos = s.index.get_loc(valid.index[n - 1])
    first_pos = s.index.get_loc(valid.index[0])
    work = s.astype("float64").copy()
    work.iloc[: seed_pos + 1] = np.nan
    work.iloc[seed_pos] = s.iloc[first_pos : seed_pos + 1].mean()
    out.iloc[seed_pos:] = work.iloc[seed_pos:].ewm(alpha=alpha, adjust=False).mean()
    return out


def ema(s: pd.Series, n: int) -> pd.Series:
    return _seeded_ewm(s, n, 2.0 / (n + 1))


def rma(s: pd.Series, n: int) -> pd.Series:
    """Wilder's moving average (a.k.a. SMMA / RMA)."""
    return _seeded_ewm(s, n, 1.0 / n)


# ---------------------------------------------------------------- oscillators
def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = rma(delta.clip(lower=0), n)
    loss = rma((-delta).clip(lower=0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = gain / loss
        out = 100 - 100 / (1 + rs)
    # all-gain window -> 100; flat window (no gains, no losses) -> 50
    out = out.where(~((loss == 0) & (gain > 0)), 100.0)
    out = out.where(~((loss == 0) & (gain == 0)), 50.0)
    return out.where(gain.notna())


def cumulative_rsi(close: pd.Series, n: int = 2, days: int = 2) -> pd.Series:
    """Sum of RSI(n) over the last `days` bars (Connors' Cumulative RSI)."""
    return rsi(close, n).rolling(days, min_periods=days).sum()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig}, index=close.index)


def ibs(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Internal Bar Strength = (C - L) / (H - L), in [0, 1]. NaN when H == L."""
    rng = (high - low).replace(0, np.nan)
    return (close - low) / rng


# ------------------------------------------------------------------ volatility
def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    tr.iloc[:1] = (high - low).iloc[:1]
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    return rma(true_range(high, low, close), n)


def atr_pct(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    return atr(high, low, close, n) / close * 100


def supertrend(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 10,
               mult: float = 3.0) -> pd.DataFrame:
    """Supertrend, same rules as TradingView's ta.supertrend (ATR = Wilder's RMA).

    Bands around hl2 = (high + low) / 2:
      upper = hl2 + mult x ATR, kept from yesterday unless it falls or the previous close
              broke above it;
      lower = hl2 - mult x ATR, kept from yesterday unless it rises or the previous close
              broke below it.
    Trend flips to up when the close crosses above the upper band and to down when it
    crosses below the lower band. `line` is the lower band in an uptrend (support / stop)
    and the upper band in a downtrend. `direction`: 1 = up, -1 = down, 0 = warming up.
    Each value uses bars up to that day only.
    """
    _check_n(n)
    a = atr(high, low, close, n).to_numpy()
    hl2 = ((high + low) / 2).to_numpy()
    c = close.to_numpy()
    up_b, lo_b = hl2 + mult * a, hl2 - mult * a
    m = len(c)
    fu, fl = np.full(m, np.nan), np.full(m, np.nan)
    d = np.zeros(m, dtype=int)
    line = np.full(m, np.nan)
    started = False
    for i in range(m):
        if np.isnan(a[i]):
            continue
        if not started:  # first bar with an ATR: start in a downtrend, like TradingView
            fu[i], fl[i], d[i], line[i] = up_b[i], lo_b[i], -1, up_b[i]
            started = True
            continue
        fl[i] = lo_b[i] if (lo_b[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        fu[i] = up_b[i] if (up_b[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        if d[i - 1] == -1:
            d[i] = 1 if c[i] > fu[i] else -1
        else:
            d[i] = -1 if c[i] < fl[i] else 1
        line[i] = fl[i] if d[i] == 1 else fu[i]
    idx = close.index
    return pd.DataFrame({"line": line, "direction": d, "upper": fu, "lower": fl}, index=idx)


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    """Columns: mid, upper, lower, pct_b, bandwidth (= (upper-lower)/mid)."""
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = (upper - lower).replace(0, np.nan)
    return pd.DataFrame(
        {
            "mid": mid,
            "upper": upper,
            "lower": lower,
            "pct_b": (close - lower) / width,
            "bandwidth": (upper - lower) / mid,
        },
        index=close.index,
    )


# ---------------------------------------------------------------------- volume
def volume_avg(volume: pd.Series, n: int = 50, include_current: bool = False) -> pd.Series:
    """Average volume. By default excludes today, so 'today vs average' is a fair comparison."""
    avg = sma(volume, n)
    return avg if include_current else avg.shift(1)


def volume_ratio(volume: pd.Series, n: int = 50) -> pd.Series:
    """Today's volume / average of the previous n days."""
    return volume / volume_avg(volume, n).replace(0, np.nan)


def vs_prior_avg(s: pd.Series, n: int = 20) -> pd.Series:
    """Today's value as a multiple of the average of the n days before it."""
    _check_n(n)
    base = s.shift(1).rolling(n, min_periods=n).mean()
    return s / base.where(base > 0)


def rolling_pct_rank(s: pd.Series, n: int) -> pd.Series:
    """Where today's value stands among the last n values, itself included: 1/n = lowest,
    1.0 = highest."""
    _check_n(n)
    return s.rolling(n, min_periods=n).rank(pct=True)


def turnover_avg(close: pd.Series, volume: pd.Series, n: int = 20) -> pd.Series:
    """Average daily traded value in ₹ (close * volume), including today."""
    return sma(close * volume, n)


# ------------------------------------------------------------- price structure
def rolling_high(s: pd.Series, n: int, include_current: bool = True) -> pd.Series:
    r = s.rolling(n, min_periods=n).max()
    return r if include_current else r.shift(1)


def rolling_low(s: pd.Series, n: int, include_current: bool = True) -> pd.Series:
    r = s.rolling(n, min_periods=n).min()
    return r if include_current else r.shift(1)


def is_at_rolling_low(s: pd.Series, n: int) -> pd.Series:
    """True when today's value equals the lowest of the last n values (e.g. Double 7s)."""
    return (s <= rolling_low(s, n)) & s.notna()


def is_at_rolling_high(s: pd.Series, n: int) -> pd.Series:
    return (s >= rolling_high(s, n)) & s.notna()


def swing_low(low: pd.Series, n: int = 10) -> pd.Series:
    """Lowest low of the last n bars including today (used for initial stops)."""
    return rolling_low(low, n)


def pct_from(s: pd.Series, ref: pd.Series) -> pd.Series:
    """Percentage distance of s from ref, e.g. distance from the 200 DMA."""
    return (s / ref - 1) * 100


def above_ma(close: pd.Series, n: int = 200) -> pd.Series:
    m = sma(close, n)
    return (close > m).where(m.notna())


def rate_of_change(s: pd.Series, n: int) -> pd.Series:
    return (s / s.shift(n) - 1) * 100


def gap_pct(open_: pd.Series, close: pd.Series) -> pd.Series:
    """Today's open vs yesterday's close, in %. Negative = gap down."""
    return (open_ / close.shift(1) - 1) * 100


def inside_bar(high: pd.Series, low: pd.Series) -> pd.Series:
    """Today's range is strictly inside yesterday's range."""
    return (high < high.shift(1)) & (low > low.shift(1))


def nr(high: pd.Series, low: pd.Series, n: int = 7) -> pd.Series:
    """Narrowest range of the last n bars (NR-n), today included."""
    rng = high - low
    return (rng <= rng.rolling(n, min_periods=n).min()) & rng.notna()


def nr7(high: pd.Series, low: pd.Series) -> pd.Series:
    return nr(high, low, 7)


def consecutive(cond: pd.Series) -> pd.Series:
    """Length of the current run of True values (0 when cond is False)."""
    c = cond.fillna(False).astype(bool)
    groups = (~c).cumsum()
    return c.astype(int).groupby(groups).cumsum()


# ------------------------------------------------------------ relative strength
def relative_strength(close: pd.Series, bench: pd.Series, n: int) -> pd.Series:
    """Excess n-day return over the benchmark, in % points (stock ROC - index ROC).

    The benchmark is aligned to the stock's dates (last known index close is used if
    the index has no bar that day).
    """
    b = bench.reindex(close.index.union(bench.index)).ffill().reindex(close.index)
    return rate_of_change(close, n) - rate_of_change(b, n)


def percentile_rank(values: pd.Series) -> pd.Series:
    """Cross-sectional percentile (0-100) of each value, e.g. RS across the universe."""
    return values.rank(pct=True) * 100


# ---------------------------------------------------------------- convenience
def add_standard_indicators(df: pd.DataFrame, bench: pd.Series | None = None) -> pd.DataFrame:
    """Return a copy of an OHLCV frame with the indicators most strategies need."""
    out = df.copy()
    c, h, lo, v = out["close"], out["high"], out["low"], out["volume"]
    out["sma5"] = sma(c, 5)
    out["sma50"] = sma(c, 50)
    out["sma200"] = sma(c, 200)
    out["ema20"] = ema(c, 20)
    out["rsi2"] = rsi(c, 2)
    out["rsi14"] = rsi(c, 14)
    out["atr14"] = atr(h, lo, c, 14)
    out["atr_pct"] = out["atr14"] / c * 100
    out["vol_ratio50"] = volume_ratio(v, 50)
    out["turnover20"] = turnover_avg(c, v, 20)
    out["dist200"] = pct_from(c, out["sma200"])
    out["ibs"] = ibs(h, lo, c)
    if bench is not None:
        out["rs63"] = relative_strength(c, bench, 63)
        out["rs126"] = relative_strength(c, bench, 126)
    return out
