"""Strategies 1-15.

Main check: run each strategy bar-by-bar on truncated data and compare the days it fires
with an independent vectorised implementation of its rule over a long random series.
Hand-built series cover patterns that random data rarely produces.
"""

import numpy as np
import pandas as pd
import pytest

from backend import indicators as ind
from backend.strategies.base import ScanContext
from backend.strategies.registry import strategy_classes
from tests.fixtures.synthetic import bdays, ohlcv_from_closes

STRATS = strategy_classes()


def market(n, start="2020-01-01", up=True):
    vals = np.linspace(100, 160, n) if up else np.linspace(160, 100, n)
    return pd.Series(vals, index=bdays(n, start))


def ctx_for(df, **kw):
    return ScanContext("TEST", bench_close=market(len(df)).set_axis(df.index), **kw)


def rough_walk(n=650, seed=11, drift=0.0008, vol=0.018):
    """Random walk with real gaps and lognormal volume (spikes happen)."""
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    prev = np.concatenate([[close[0]], close[:-1]])
    open_ = prev * np.exp(rng.normal(0, vol * 0.7, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    volume = 1e6 * np.exp(rng.normal(0, 0.6, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "adj_close": close, "volume": volume}, index=bdays(n))


def reference(df):
    o, h, lo, c, v = df.open, df.high, df.low, df.close, df.volume
    sma50, sma200 = ind.sma(c, 50), ind.sma(c, 200)
    ema20, rsi2 = ind.ema(c, 20), ind.rsi(c, 2)
    vr = ind.volume_ratio(v, 50)
    m = ind.macd(c)
    bb = ind.bollinger(c)
    up200 = c > sma200
    lower = (h < h.shift()) & (lo < lo.shift())
    base_hi = h.shift(1).rolling(30).max()
    base_lo = lo.shift(1).rolling(30).min()
    bw = bb.bandwidth
    squeeze = (bw <= ind.rolling_low(bw, 126)).astype(float).rolling(10).max() > 0
    return {
        "trend_pullback": (c > sma50) & up200 & (lo <= ema20) & (ema20 <= c),
        "base_breakout": ((base_hi - base_lo) / base_hi <= 0.15) & (c > base_hi)
        & (base_hi >= c.shift()) & (vr >= 1.5),
        "rsi2_trend": up200 & (rsi2 < 10),
        "bollinger_squeeze": squeeze & (c > bb.upper) & (c.shift() <= bb.upper.shift()),
        "inside_bar_nr7": (c > sma50) & (sma50 > sma200)
        & (ind.inside_bar(h, lo) | ind.nr7(h, lo)),
        "macd_cross": up200 & (m.macd > m.signal) & (m.macd.shift() <= m.signal.shift()),
        "cumulative_rsi": up200 & (rsi2 + rsi2.shift() < 35),
        "double_sevens": up200 & (c <= c.rolling(7).min()),
        "three_lower_lows": up200 & (ind.consecutive(lower) >= 3),
        "bollinger_pctb": up200 & (bb.pct_b < 0),
        "ibs": up200 & (ind.ibs(h, lo, c) < 0.2),
        "rsi2_volume": up200 & (rsi2 < 5) & (vr > 2),
        "gap_down_reclaim": up200 & ((o / c.shift() - 1) * 100 <= -2) & (o < c) & (c < c.shift()),
    }


DF = rough_walk()
REF = reference(DF)


@pytest.mark.parametrize("key", list(REF))
def test_bar_by_bar_matches_reference(key):
    strat = STRATS[key]()
    start = max(strat.min_bars, 200) + 5
    bench = market(len(DF)).set_axis(DF.index)
    fired, signals = [], []
    for t in range(start, len(DF)):
        ctx = ScanContext("TEST", bench_close=bench.iloc[: t + 1], universes=("nifty100",))
        sig = strat.scan(DF.iloc[: t + 1], ctx)
        if sig:
            fired.append(DF.index[t])
            signals.append(sig)
    expected = list(REF[key].iloc[start:][REF[key].iloc[start:].fillna(False)].index)
    assert fired == expected
    if key not in {"base_breakout", "bollinger_squeeze"}:  # rare in random data
        assert fired, "reference never fires; the comparison would be vacuous"
    for s in signals:
        assert s.date == pd.Timestamp(s.date).date() and 0 < s.stop < s.entry_trigger
        if s.target1 is not None:
            assert s.target1 > s.entry_trigger
        if s.category == "trend" and s.entry_type == "stop":
            assert s.target2 > s.target1


@pytest.mark.parametrize("key", [k for k, c in STRATS.items()
                                 if c.category == "mean_reversion" and k in REF])
def test_mean_reversion_needs_bull_market(key):
    strat = STRATS[key]()
    hits = REF[key][REF[key].fillna(False)].index
    t = DF.index.get_loc(hits[-1])
    part = DF.iloc[: t + 1]
    bear = ScanContext("T", bench_close=market(len(part), up=False).set_axis(part.index),
                       universes=("nifty100",))
    bull = ScanContext("T", bench_close=market(len(part)).set_axis(part.index),
                       universes=("nifty100",))
    assert strat.scan(part, bull) is not None
    assert strat.scan(part, bear) is None
    assert strat.scan(part, ScanContext("T")) is None  # unknown regime -> no trade


# ------------------------------------------------------------- hand-built patterns
def uptrend(n=300, rate=1.002, start=100.0):
    return [start * rate**i for i in range(n)]


def test_trend_pullback_levels():
    closes = uptrend()
    df = ohlcv_from_closes(closes, spread=0.003)
    e_prev = ind.ema(df.close, 20).iloc[-2]
    i = len(df) - 1
    df.iloc[i, :4] = [e_prev * 1.01, e_prev * 1.015, e_prev * 0.99, e_prev * 1.002]
    sig = STRATS["trend_pullback"]().scan(df, ctx_for(df))
    assert sig and sig.entry_trigger == round(e_prev * 1.015 * 1.001, 2)
    atr = ind.atr(df.high, df.low, df.close).iloc[-1]
    swing = df.low.iloc[-10:].min() * 0.999
    assert sig.stop == round(max(swing, sig.entry_trigger - 1.5 * atr), 2)
    r = sig.entry_trigger - sig.stop
    assert sig.target1 == pytest.approx(sig.entry_trigger + 2 * r, abs=0.011)
    df.iloc[i, 2] = e_prev * 1.0015  # low no longer reaches the EMA
    assert STRATS["trend_pullback"]().scan(df, ctx_for(df)) is None


def base_df(breakout_volume=2e6):
    closes = uptrend(250, 1.0025, 56) + [102, 106] * 15 + [110]
    df = ohlcv_from_closes(closes, spread=0.01, volume=1e6)
    df.iloc[-1, df.columns.get_loc("volume")] = breakout_volume
    return df


def test_base_breakout():
    df = base_df()
    sig = STRATS["base_breakout"]().scan(df, ctx_for(df))
    assert sig and sig.features["base_high"] == round(df.high.iloc[-31:-1].max(), 2)
    assert STRATS["base_breakout"]().scan(base_df(1.2e6), ctx_for(df)) is None


def segments(start, legs):
    """Geometric interpolation through (bars, target) legs."""
    out = [start]
    for bars, target in legs:
        out += list(out[-1] * (target / out[-1]) ** (np.arange(1, bars + 1) / bars))
    return out


def vcp_df(last_pullback=0.96):
    closes = uptrend(260, 1.0025, 104)  # ends ~200
    closes = segments(closes[-1], [(10, 200 * 0.85), (10, 198), (8, 198 * 0.92), (8, 197),
                                   (6, 197 * last_pullback), (5, 195)])
    closes = uptrend(260, 1.0025, 104)[:-1] + closes
    df = ohlcv_from_closes(closes, spread=0.002, volume=1e6)
    df.iloc[-10:, df.columns.get_loc("volume")] = 4e5
    return df


def test_vcp():
    df = vcp_df()
    sig = STRATS["vcp"]().scan(df, ctx_for(df))
    assert sig and sig.features["contractions"] == 3
    pivot = df.high.iloc[-12:-5].max()
    assert sig.features["pivot"] == round(pivot, 2)
    assert sig.entry_trigger == round(pivot * 1.001, 2)
    assert STRATS["vcp"]().scan(vcp_df(last_pullback=0.89), ctx_for(df)) is None  # deeper


def test_high_momentum_needs_top_rs():
    df = ohlcv_from_closes(uptrend())
    s = STRATS["high_momentum"]()
    assert s.scan(df, ctx_for(df, rs_rank_3m=92, rs_rank_6m=85)) is not None
    assert s.scan(df, ctx_for(df, rs_rank_3m=92, rs_rank_6m=70)) is None
    assert s.scan(df, ctx_for(df)) is None


def test_bollinger_squeeze():
    rng = np.random.default_rng(5)
    closes = list(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, 220))))
    flat = closes[-1]
    # quiet stretch whose swings keep shrinking, so band width ends at its 6-month low
    closes += [flat * (1 + 0.004 * (1 - i / 45) * (-1) ** i) for i in range(40)] + [flat * 1.03]
    df = ohlcv_from_closes(closes, spread=0.002)
    s = STRATS["bollinger_squeeze"]()
    assert s.scan(df, ctx_for(df)) is not None
    assert s.scan(df.iloc[:-1], ctx_for(df.iloc[:-1])) is None


def test_inside_bar_stop_is_bar_low_when_tighter():
    df = ohlcv_from_closes(uptrend(), spread=0.01)
    prev = df.iloc[-2]
    df.iloc[-1, :4] = [prev.close, prev.high * 0.999, prev.low * 1.001, prev.close]
    sig = STRATS["inside_bar_nr7"]().scan(df, ctx_for(df))
    assert sig and sig.features["inside_bar"]
    atr = ind.atr(df.high, df.low, df.close).iloc[-1]
    assert sig.stop == round(max(df.low.iloc[-1] * 0.999, sig.entry_trigger - 1.5 * atr), 2)


def test_gap_down_reclaim_levels():
    df = ohlcv_from_closes(uptrend(), spread=0.003)
    pc = df.close.iloc[-2]
    df.iloc[-1, :4] = [pc * 0.97, pc * 0.99, pc * 0.965, pc * 0.985]
    sig = STRATS["gap_down_reclaim"]().scan(df, ctx_for(df))
    assert sig.entry_type == "close" and sig.entry_trigger == round(pc * 0.985, 2)
    assert sig.target1 == round(pc, 2) and sig.features["gap_pct"] == pytest.approx(-3.0)


def test_bollinger_pctb_target_is_middle_band():
    df = ohlcv_from_closes(uptrend()[:-1] + [uptrend()[-2] * 0.94], spread=0.003)
    sig = STRATS["bollinger_pctb"]().scan(df, ctx_for(df))
    assert sig.entry_type == "open" and sig.target1 == round(ind.sma(df.close, 20).iloc[-1], 2)
    atr = ind.atr(df.high, df.low, df.close).iloc[-1]
    assert sig.stop == round(sig.entry_trigger - 3 * atr, 2)


def test_ibs_large_cap_filter():
    df = ohlcv_from_closes(uptrend(), spread=0.01, volume=1000)  # tiny turnover
    df.iloc[-1, :4] = [df.close.iloc[-2], df.high.iloc[-1], df.low.iloc[-1],
                       df.low.iloc[-1] * 1.001]
    s = STRATS["ibs"]()
    assert s.scan(df, ctx_for(df, universes=("nifty100",))) is not None
    assert s.scan(df, ctx_for(df, universes=("nifty500",))) is None
