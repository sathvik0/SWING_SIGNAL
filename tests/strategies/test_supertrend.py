"""Supertrend indicator and strategy 18 (Supertrend flip)."""

import math

import numpy as np
import pandas as pd
import pytest

from backend import indicators as ind
from backend.strategies.base import ScanContext
from backend.strategies.common import frame
from backend.strategies.registry import strategy_classes
from tests.strategies.test_strategies import market, rough_walk

STRAT = strategy_classes()["supertrend"]


def pine_supertrend(h, lo, c, n=10, factor=3.0):
    """Line-by-line port of TradingView's pine_supertrend() (direction -1 = up there)."""
    atr = ind.atr(h, lo, c, n).tolist()
    src = ((h + lo) / 2).tolist()
    close = c.tolist()
    up_prev = lo_prev = st_prev = None
    dirs, lines = [], []
    for i in range(len(close)):
        if math.isnan(atr[i]):
            dirs.append(0)
            lines.append(np.nan)
            continue
        upper, lower = src[i] + factor * atr[i], src[i] - factor * atr[i]
        prev_lower = lo_prev if lo_prev is not None else 0.0  # nz(lowerBand[1])
        prev_upper = up_prev if up_prev is not None else 0.0
        lower = lower if (lower > prev_lower or close[i - 1] < prev_lower) else prev_lower
        upper = upper if (upper < prev_upper or close[i - 1] > prev_upper) else prev_upper
        if i == 0 or math.isnan(atr[i - 1]):
            direction = 1
        elif st_prev == prev_upper:
            direction = -1 if close[i] > upper else 1
        else:
            direction = 1 if close[i] < lower else -1
        st = lower if direction == -1 else upper
        dirs.append(-direction)  # convert: +1 = up
        lines.append(st)
        up_prev, lo_prev, st_prev = upper, lower, st
    return pd.Series(dirs, index=c.index), pd.Series(lines, index=c.index)


@pytest.mark.parametrize("seed", [1, 7, 23])
def test_supertrend_matches_tradingview_port(seed):
    df = rough_walk(n=500, seed=seed, vol=0.025)
    st = ind.supertrend(df.high, df.low, df.close)
    d_ref, line_ref = pine_supertrend(df.high, df.low, df.close)
    assert (st.direction == d_ref).all()
    np.testing.assert_allclose(st.line.to_numpy(), line_ref.to_numpy(), rtol=1e-12)
    assert (st.direction.diff().abs() == 2).sum() >= 4  # it actually flips


def test_supertrend_properties_and_no_lookahead():
    df = rough_walk(n=400, seed=3, vol=0.025)
    st = ind.supertrend(df.high, df.low, df.close)
    up, down = st.direction == 1, st.direction == -1
    assert (st.line[up] < df.close[up]).all() and (st.line[down] > df.close[down]).all()
    # the line never falls during an uptrend (it is a trailing stop)
    same = up & up.shift(1, fill_value=False)
    assert (st.line[same] >= st.line.shift(1)[same] - 1e-9).all()
    cut = ind.supertrend(df.high.iloc[:250], df.low.iloc[:250], df.close.iloc[:250])
    pd.testing.assert_frame_equal(cut, st.iloc[:250])


def test_bar_by_bar_matches_reference():
    df = rough_walk(n=700, seed=11, drift=0.0012, vol=0.022)
    strat = STRAT()
    bench = market(len(df)).set_axis(df.index)
    f = frame(df)
    st = ind.supertrend(df.high, df.low, df.close)
    entry = df.high * 1.001
    stop = st.line * 0.999
    ref = (df.close > f.sma200) & (st.direction == 1) & (st.direction.shift() == -1) \
        & (entry - stop > 0) & (entry - stop <= entry * 0.15)
    start = 205
    fired = []
    for t in range(start, len(df)):
        sig = strat.scan(df.iloc[: t + 1], ScanContext("T", bench_close=bench.iloc[: t + 1]))
        if sig:
            fired.append(df.index[t])
            assert sig.stop == pytest.approx(round(st.line.iloc[t] * 0.999, 2))
            assert sig.entry_trigger > sig.stop and sig.target1 > sig.entry_trigger
            assert sig.target2 is None and sig.entry_type == "stop"
    expected = list(ref.iloc[start:][ref.iloc[start:]].index)
    assert fired == expected and len(fired) >= 3


def test_trailing_stop_follows_the_line_and_only_rises():
    df = rough_walk(n=600, seed=11, drift=0.0012, vol=0.022)
    f = frame(df)
    strat = STRAT()
    st = ind.supertrend(df.high, df.low, df.close)
    t = int(np.flatnonzero((st.direction == 1).to_numpy() & (np.arange(len(df)) > 300))[0])
    line = st.line.iloc[t]
    assert strat.trail_stop(f.iloc[: t + 1], 0.0, 100.0) == pytest.approx(round(line * 0.999, 2))
    assert strat.trail_stop(f.iloc[: t + 1], line * 2, 100.0) is None  # never lowers the stop
    down = int(np.flatnonzero((st.direction == -1).to_numpy() & (np.arange(len(df)) > 300))[0])
    assert strat.trail_stop(f.iloc[: down + 1], 0.0, 100.0) is None
    # a fresh instance (no cache) gives the same value as the cached path
    assert STRAT().trail_stop(f.iloc[: t + 1], 0.0, 100.0) == strat.trail_stop(
        f.iloc[: t + 1], 0.0, 100.0)
