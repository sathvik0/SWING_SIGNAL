import math

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend import indicators as ind
from tests.fixtures.synthetic import bdays, ohlcv_from_closes, random_walk

S = lambda values: pd.Series(values, index=bdays(len(values)), dtype="float64")  # noqa: E731


# --------------------------------------------------------- slow reference versions
def ref_seeded(values, n, alpha):
    out = [math.nan] * len(values)
    vals = list(values)
    first = next(i for i, v in enumerate(vals) if not math.isnan(v))
    seed_i = first + n - 1
    if seed_i >= len(vals):
        return out
    prev = sum(vals[first : seed_i + 1]) / n
    out[seed_i] = prev
    for i in range(seed_i + 1, len(vals)):
        prev = alpha * vals[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def ref_rsi(closes, n):
    gains = [math.nan] + [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [math.nan] + [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    g, lo = ref_seeded(gains, n, 1 / n), ref_seeded(losses, n, 1 / n)
    out = []
    for a, b in zip(g, lo, strict=True):
        if math.isnan(a):
            out.append(math.nan)
        elif b == 0:
            out.append(100.0 if a > 0 else 50.0)
        else:
            out.append(100 - 100 / (1 + a / b))
    return out


# ------------------------------------------------------------- hand-computed values
def test_sma_hand():
    assert ind.sma(S([1, 2, 3, 4, 5]), 3).tolist()[2:] == [2, 3, 4]
    assert ind.sma(S([1, 2, 3, 4, 5]), 3).isna().sum() == 2


def test_ema_seeded_with_sma():
    # n=3, alpha=0.5: seed = mean(2,4,6)=4 ; next = 0.5*8 + 0.5*4 = 6 ; next = 0.5*10+0.5*6 = 8
    out = ind.ema(S([2, 4, 6, 8, 10]), 3)
    assert out.isna().tolist() == [True, True, False, False, False]
    assert out.tolist()[2:] == pytest.approx([4, 6, 8])


def test_ema_constant_is_constant():
    assert ind.ema(S([7.0] * 50), 10).dropna().eq(7.0).all()


def test_rsi2_hand():
    # deltas: +1, -0.5, +1  -> seed gain .5 loss .25 -> RSI 66.67 ; then 85.71
    out = ind.rsi(S([10, 11, 10.5, 11.5]), 2)
    assert math.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx(200 / 3)
    assert out.iloc[3] == pytest.approx(600 / 7)


def test_rsi_extremes():
    assert ind.rsi(S(range(1, 30)), 14).dropna().eq(100).all()
    assert ind.rsi(S(range(30, 1, -1)), 14).dropna().eq(0).all()
    assert ind.rsi(S([5.0] * 30), 14).dropna().eq(50).all()


def test_cumulative_rsi_is_two_day_sum():
    c = random_walk(100)["close"]
    r = ind.rsi(c, 2)
    cum = ind.cumulative_rsi(c, 2, 2)
    assert cum.iloc[50] == pytest.approx(r.iloc[49] + r.iloc[50])


def test_true_range_and_atr_hand():
    h, lo, c = S([10, 12, 11, 15]), S([8, 9, 9, 12]), S([9, 11, 10, 14])
    # TR: 2, max(3,|12-9|,|9-9|)=3, max(2,|11-11|,|9-11|)=2, max(3,|15-10|,|12-10|)=5
    assert ind.true_range(h, lo, c).tolist() == [2, 3, 2, 5]
    # ATR(2): seed mean(2,3)=2.5 ; (2.5*1+2)/2=2.25 ; (2.25+5)/2=3.625
    assert ind.atr(h, lo, c, 2).tolist()[1:] == pytest.approx([2.5, 2.25, 3.625])


def test_bollinger_hand():
    c = S([1, 2, 3, 4, 5])
    bb = ind.bollinger(c, 5, 2)
    sd = np.std([1, 2, 3, 4, 5])  # population
    assert bb["mid"].iloc[-1] == 3
    assert bb["upper"].iloc[-1] == pytest.approx(3 + 2 * sd)
    assert bb["pct_b"].iloc[-1] == pytest.approx((5 - (3 - 2 * sd)) / (4 * sd))
    assert bb["bandwidth"].iloc[-1] == pytest.approx(4 * sd / 3)


def test_bollinger_flat_series():
    bb = ind.bollinger(S([4.0] * 25), 20)
    assert bb["bandwidth"].dropna().eq(0).all()
    assert bb["pct_b"].isna().all()


def test_macd_components():
    c = random_walk(200)["close"]
    m = ind.macd(c)
    assert np.allclose((m["macd"] - m["signal"]).dropna(), m["hist"].dropna())
    assert m["macd"].first_valid_index() == c.index[25]
    assert m["signal"].first_valid_index() == c.index[25 + 8]


def test_ibs():
    out = ind.ibs(S([10, 10, 10]), S([8, 8, 10]), S([8, 9.5, 10]))
    assert out.iloc[0] == 0 and out.iloc[1] == pytest.approx(0.75) and math.isnan(out.iloc[2])


def test_volume_ratio_excludes_today():
    v = S([100] * 50 + [300])
    assert ind.volume_ratio(v, 50).iloc[-1] == pytest.approx(3.0)
    assert ind.volume_avg(v, 50, include_current=True).iloc[-1] == pytest.approx(104.0)


def test_turnover_avg():
    assert ind.turnover_avg(S([10, 20]), S([5, 5]), 2).iloc[-1] == pytest.approx(75)


def test_rolling_extremes():
    s = S([5, 3, 4, 2, 6])
    assert ind.rolling_low(s, 3).tolist()[2:] == [3, 2, 2]
    assert ind.rolling_high(s, 3, include_current=False).tolist()[3:] == [5, 4]
    assert ind.is_at_rolling_low(s, 3).tolist() == [False, False, False, True, False]
    assert ind.is_at_rolling_high(s, 2).tolist() == [False, False, True, False, True]


def test_inside_bar_and_nr7():
    h = S([10, 9, 9.5, 12, 11])
    lo = S([5, 6, 5.5, 4, 5])
    assert ind.inside_bar(h, lo).tolist() == [False, True, False, False, True]
    rng = [5, 4, 3, 2.5, 2, 1.8, 1.5, 3, 1.0]
    hh = S([10 + r for r in rng])
    ll = S([10] * len(rng))
    assert ind.nr7(hh, ll).tolist() == [False] * 6 + [True, False, True]


def test_consecutive():
    c = pd.Series([True, True, False, True, True, True, False])
    assert ind.consecutive(c).tolist() == [1, 2, 0, 1, 2, 3, 0]


def test_gap_pct_and_roc():
    o, c = S([100, 95]), S([100, 98])
    assert ind.gap_pct(o, c).iloc[1] == pytest.approx(-5)
    assert ind.rate_of_change(S([100, 110, 121]), 2).iloc[2] == pytest.approx(21)


def test_pct_from_and_above_ma():
    c = S(list(range(1, 11)))
    assert ind.pct_from(S([110]), S([100])).iloc[0] == pytest.approx(10)
    am = ind.above_ma(c, 5)
    assert am.iloc[:4].isna().all() and bool(am.iloc[-1]) is True


def test_relative_strength_aligns_missing_benchmark_days():
    idx = bdays(5)
    stock = pd.Series([100, 102, 104, 106, 110], index=idx, dtype=float)
    bench = pd.Series([100, 101, 103], index=idx[[0, 1, 3]], dtype=float)  # 2 days missing
    rs = ind.relative_strength(stock, bench, 4)
    # stock +10% ; bench uses last known (103) on the final day -> +3%  => 7 points
    assert rs.iloc[-1] == pytest.approx(7.0)


def test_percentile_rank():
    r = ind.percentile_rank(pd.Series({"A": 1, "B": 5, "C": 3, "D": 9}))
    assert r["D"] == 100 and r["A"] == 25


def test_swing_low():
    assert ind.swing_low(S([5, 4, 6, 7, 8]), 3).iloc[-1] == 6


def test_period_validation():
    with pytest.raises(ValueError):
        ind.sma(S([1, 2]), 0)


# ------------------------------------------------- vectorised vs. slow reference
@pytest.mark.parametrize("n", [2, 5, 14])
def test_ema_rma_match_reference(n):
    c = random_walk(300, seed=n)["close"]
    assert np.allclose(ind.ema(c, n), ref_seeded(c.tolist(), n, 2 / (n + 1)), equal_nan=True)
    assert np.allclose(ind.rma(c, n), ref_seeded(c.tolist(), n, 1 / n), equal_nan=True)


@pytest.mark.parametrize("n", [2, 3, 14])
def test_rsi_matches_reference(n):
    c = random_walk(300, seed=10 + n)["close"]
    assert np.allclose(ind.rsi(c, n), ref_rsi(c.tolist(), n), equal_nan=True)


# ----------------------------------------------------------------- no lookahead
df_rw = random_walk(400, seed=42)
bench_rw = random_walk(400, seed=7)["close"]

CAUSAL_CASES = {
    "sma": lambda d: ind.sma(d.close, 20),
    "ema": lambda d: ind.ema(d.close, 20),
    "rsi2": lambda d: ind.rsi(d.close, 2),
    "rsi14": lambda d: ind.rsi(d.close, 14),
    "cum_rsi": lambda d: ind.cumulative_rsi(d.close),
    "atr": lambda d: ind.atr(d.high, d.low, d.close, 14),
    "macd": lambda d: ind.macd(d.close)["hist"],
    "bb_pctb": lambda d: ind.bollinger(d.close)["pct_b"],
    "bb_width": lambda d: ind.bollinger(d.close)["bandwidth"],
    "ibs": lambda d: ind.ibs(d.high, d.low, d.close),
    "vol_ratio": lambda d: ind.volume_ratio(d.volume, 50),
    "turnover": lambda d: ind.turnover_avg(d.close, d.volume),
    "roll_high": lambda d: ind.rolling_high(d.high, 40),
    "at_low7": lambda d: ind.is_at_rolling_low(d.close, 7),
    "inside": lambda d: ind.inside_bar(d.high, d.low),
    "nr7": lambda d: ind.nr7(d.high, d.low),
    "gap": lambda d: ind.gap_pct(d.open, d.close),
    "rs": lambda d: ind.relative_strength(d.close, bench_rw.loc[: d.index[-1]], 63),
    "consec": lambda d: ind.consecutive(d.close < d.close.shift(1)),
    "std": lambda d: ind.add_standard_indicators(d, bench_rw.loc[: d.index[-1]])["rs126"],
}


@pytest.mark.parametrize("name", list(CAUSAL_CASES))
def test_indicator_is_causal(name):
    """Value at bar t must be identical whether or not later bars exist."""
    fn = CAUSAL_CASES[name]
    full = fn(df_rw)
    for cut in (210, 260, 333):
        part = fn(df_rw.iloc[:cut])
        pd.testing.assert_series_equal(
            part, full.iloc[:cut], check_names=False, check_freq=False, check_dtype=False
        )


# ------------------------------------------------------------- property tests
prices = st.lists(st.floats(1, 10_000, allow_nan=False), min_size=30, max_size=120)


@settings(max_examples=60, deadline=None)
@given(prices)
def test_rsi_bounded(values):
    r = ind.rsi(S(values), 2).dropna()
    assert ((r >= 0) & (r <= 100)).all()


@settings(max_examples=60, deadline=None)
@given(prices)
def test_bollinger_ordered(values):
    bb = ind.bollinger(S(values), 20).dropna(subset=["mid"])
    assert (bb["lower"] <= bb["mid"] + 1e-9).all() and (bb["mid"] <= bb["upper"] + 1e-9).all()


@settings(max_examples=60, deadline=None)
@given(prices)
def test_atr_and_ibs_bounds(values):
    d = ohlcv_from_closes(values)
    assert (ind.atr(d.high, d.low, d.close, 5).dropna() >= 0).all()
    i = ind.ibs(d.high, d.low, d.close).dropna()
    assert ((i >= 0) & (i <= 1)).all()
