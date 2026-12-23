"""Strategy 19 (Liquidity sweep)."""

import numpy as np
import pandas as pd
import pytest

from backend.strategies.common import frame
from backend.strategies.registry import strategy_classes
from tests.fixtures.synthetic import ohlcv_from_closes
from tests.strategies.test_strategies import ctx_for, rough_walk

STRAT = strategy_classes()["liquidity_sweep"]


def swept(low=None, close=None, high=None, low_age=10):
    """Uptrend with a swing low `low_age` days before the last bar, which sweeps it."""
    df = ohlcv_from_closes([100 * 1.002**i for i in range(300)], spread=0.003)
    i, k = len(df) - 1, len(df) - 1 - low_age
    level = float(df.low.iloc[i - 20:i].min()) * 0.98
    df.iloc[k, df.columns.get_loc("low")] = level
    top = high or level * 1.02
    df.iloc[i, :4] = [level * 1.005, top, low or level * 0.99, close or level * 1.015]
    return df, level


def test_sweep_levels():
    df, level = swept()
    sig = STRAT().scan(df, ctx_for(df))
    x = df.iloc[-1]
    assert sig.entry_trigger == round(x.high * 1.001, 2) and sig.entry_type == "stop"
    assert sig.stop == round(x.low * 0.999, 2)
    risk = sig.entry_trigger - sig.stop
    assert sig.target1 == pytest.approx(sig.entry_trigger + 2 * risk, abs=0.011)
    assert sig.target2 == pytest.approx(sig.entry_trigger + 3 * risk, abs=0.011)
    assert sig.features["swept_level"] == round(level, 2)
    assert sig.features["sweep_depth_pct"] == pytest.approx(1.0, abs=0.01)
    assert f"{df.index[-11]:%d %b}" in sig.rationale


def test_what_is_not_a_sweep():
    _, level = swept()
    cases = {
        "did not reach the low": swept(low=level * 1.001),
        "closed below it": swept(close=level * 0.995),
        "closed in the lower half of the range": swept(close=level * 1.001),
        "the low is too recent": swept(low_age=3),
        "the low is too old": swept(low_age=25),
    }
    for why, (df, _) in cases.items():
        assert STRAT().scan(df, ctx_for(df)) is None, why
    df, _ = swept()
    df.iloc[:200, :4] *= 3  # now below the 200 DMA
    assert STRAT().scan(df, ctx_for(df)) is None


def test_bar_by_bar_matches_a_plain_loop():
    """Same days as a naive version of the rule, on data cut off at each day."""
    fired, expected = [], []
    for seed in (2, 9):
        df = rough_walk(n=600, seed=seed)
        cand = STRAT().candidates(frame(df), None)
        for t in range(205, len(df)):
            part = df.iloc[: t + 1]
            if STRAT().scan(part, ctx_for(part)):
                fired.append((seed, t))
            prev, x = part.iloc[-21:-1], part.iloc[-1]
            age = 20 - int(np.argmin(prev.low.to_numpy()))
            ok = (x.close > part.close.iloc[-200:].mean() and age >= 5
                  and x.low < prev.low.min() < x.close
                  and x.close >= (x.high + x.low) / 2)
            assert bool(cand.iloc[t]) == ok
            if ok:
                expected.append((seed, t))
    assert fired == expected and len(fired) >= 3
    assert pd.Series(fired).is_unique
