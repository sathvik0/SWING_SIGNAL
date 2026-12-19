"""17. Claude_Strategy: bar-by-bar against an independent reference, plus its filters."""

import numpy as np
import pandas as pd
import pytest

from backend import indicators as ind
from backend.strategies.base import ScanContext
from backend.strategies.registry import strategy_classes
from tests.strategies.test_strategies import market, rough_walk

STRAT = strategy_classes()["claude_strategy"]


def reference(df, rs6):
    c = df.close
    sma50, sma200 = ind.sma(c, 50), ind.sma(c, 200)
    rsi2 = ind.rsi(c, 2)
    atr_pct = ind.atr(df.high, df.low, c, 14) / c * 100
    return ((c / sma200 - 1) * 100 >= 15) & (sma50 > sma200) & (atr_pct >= 3) \
        & (rsi2 + rsi2.shift() < 20) & (rs6 >= 60)


@pytest.fixture(scope="module")
def walk():
    # strong drift + high volatility so the setup actually occurs
    df = rough_walk(n=900, seed=5, drift=0.0025, vol=0.03)
    rs6 = pd.Series(np.where(np.arange(len(df)) % 120 < 80, 75.0, 40.0), index=df.index)
    return df, rs6


def test_bar_by_bar_matches_reference(walk):
    df, rs6 = walk
    strat = STRAT()
    bench = market(len(df)).set_axis(df.index)
    start = 210
    fired = []
    for t in range(start, len(df)):
        ctx = ScanContext("T", bench_close=bench.iloc[: t + 1], rs_rank_6m=float(rs6.iloc[t]))
        sig = strat.scan(df.iloc[: t + 1], ctx)
        if sig:
            fired.append(df.index[t])
            assert sig.entry_type == "open" and 0 < sig.stop < sig.entry_trigger
    ref = reference(df, rs6).iloc[start:]
    expected = list(ref[ref.fillna(False)].index)
    assert fired == expected
    assert len(fired) >= 5, "reference rarely fires; the comparison would be vacuous"


def test_needs_bull_market_and_rs(walk):
    df, rs6 = walk
    hits = reference(df, rs6)
    t = df.index.get_loc(hits[hits.fillna(False)].index[-1])
    part = df.iloc[: t + 1]
    bull = market(len(part)).set_axis(part.index)
    bear = market(len(part), up=False).set_axis(part.index)
    strat = STRAT()
    assert strat.scan(part, ScanContext("T", bench_close=bull, rs_rank_6m=75)) is not None
    assert strat.scan(part, ScanContext("T", bench_close=bear, rs_rank_6m=75)) is None
    assert strat.scan(part, ScanContext("T", bench_close=bull, rs_rank_6m=50)) is None
    assert strat.scan(part, ScanContext("T", bench_close=bull)) is None  # RS unknown


def test_exit_is_first_close_above_5dma(walk):
    df, _ = walk
    from backend.strategies.common import frame

    f = frame(df)
    assert (STRAT().exit_signal(f) == (f.close > f.sma5)).all()
