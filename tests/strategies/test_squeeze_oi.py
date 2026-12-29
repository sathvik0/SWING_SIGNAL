"""Strategy 20 (Squeeze + open interest): signals, filters, lookahead."""

import numpy as np
import pandas as pd
import pytest

from backend.backtest.fno_report import filtered_signals
from backend.core.config import FuturesConfig
from backend.data.fno_frame import Contracts, FnoStock
from backend.strategies.base import ScanContext
from backend.strategies.common import frame
from backend.strategies.registry import load_strategies
from backend.strategies.s20_squeeze_oi import SqueezeOI

EMPTY = Contracts(*[np.empty((0, 0))] * 7)


def make(close, volume=None, oi_chg=None) -> pd.DataFrame:
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2020-01-01", periods=len(close))
    f = pd.DataFrame({"open": close, "high": close * 1.005, "low": close * 0.995, "close": close,
                      "volume": 1e6 if volume is None else volume}, index=idx)
    f = frame(f)
    f["vol_x"] = f.volume / f.volume.shift(1).rolling(20).mean()
    f["oi_chg_pct"] = 0.0 if oi_chg is None else oi_chg
    f["deliv_pct"], f["deliv_x"] = 40.0, 1.0
    f["member"], f["turnover_cr"], f["results_in"], f["banned"] = True, 100.0, np.nan, False
    return f


def quiet_then(move: float, vol=2.5e6, oi=5.0, quiet=10) -> pd.DataFrame:
    """190 lively days, `quiet` calm ones, then one day that moves by `move`."""
    lively = 100 + 5 * np.sin(np.arange(190) / 3)
    calm = lively[-1] + 0.05 * np.sin(np.arange(quiet + 20))
    close = np.r_[lively, calm, calm[-1] * (1 + move)]
    v = np.full(len(close), 1e6)
    v[-1] = vol
    chg = np.zeros(len(close))
    chg[-1] = oi
    return make(close, v, chg)


@pytest.mark.parametrize("move,side", [(0.04, 1), (-0.04, -1), (0.0001, 0)])
def test_breakout_direction(move, side):
    assert SqueezeOI().signals(quiet_then(move)).iloc[-1] == side


@pytest.mark.parametrize("change", [{"vol": 1.9e6}, {"oi": 2.9}, {"oi": np.nan}, {"oi": -5.0}])
def test_every_condition_is_needed(change):
    assert SqueezeOI().signals(quiet_then(0.04, **change)).iloc[-1] == 0


def test_thresholds_are_inclusive():
    assert SqueezeOI().signals(quiet_then(0.04, vol=2.0e6, oi=3.0)).iloc[-1] == 1


def test_no_squeeze_no_signal():
    # swings that keep growing: the bands are never narrow for the last six months
    close = 100 + np.linspace(1, 8, 220) * np.sin(np.arange(220) / 3)
    close[-1] = 135
    v, chg = np.full(220, 1e6), np.zeros(220)
    v[-1], chg[-1] = 3e6, 10
    assert SqueezeOI().signals(make(close, v, chg)).iloc[-1] == 0


def noisy(n=700, seed=3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    vol = np.repeat(rng.choice([0.002, 0.03], n // 10 + 1), 10)[:n]
    return make(100 * np.exp(np.cumsum(rng.normal(0, vol))), rng.lognormal(13, 0.6, n),
                rng.normal(1, 4, n))


def slow_rule(f: pd.DataFrame, t: int) -> int:
    """The rule as written in the brief, one day at a time."""
    def band(i):
        w = f.close.iloc[i - 19: i + 1]
        return w.mean(), w.std(ddof=0)

    def width(i):
        m, s = band(i)
        return 4 * s / m

    def tight(i):
        last = [width(j) for j in range(i - 125, i + 1)]
        return sum(x <= last[-1] for x in last) / 126 <= 0.10

    if t < 151 or not any(tight(i) for i in range(t - 5, t)):
        return 0
    if f.volume.iloc[t] < 2 * f.volume.iloc[t - 20: t].mean() or not f.oi_chg_pct.iloc[t] >= 3:
        return 0
    m, s = band(t)
    c = f.close.iloc[t]
    return 1 if c > m + 2 * s else -1 if c < m - 2 * s else 0


def test_matches_a_slow_day_by_day_version():
    found = []
    for seed in (13, 23, 24):
        f = noisy(seed=seed)
        g = SqueezeOI().signals(f)
        near = [t for t in range(160, len(f)) if f.vol_x.iloc[t] >= 1.8]
        for t in near:
            assert g.iloc[t] == slow_rule(f, t), (seed, t)
        found += [x for x in g if x]
    assert 1 in found and -1 in found


def test_no_lookahead():
    f = noisy(seed=23)
    full = SqueezeOI().signals(f)
    raw = f[["open", "high", "low", "close", "volume", "oi_chg_pct"]]
    for t in np.flatnonzero(full.to_numpy())[:6].tolist() + [300, 450]:
        cut = frame(raw.iloc[: t + 1])
        cut["vol_x"] = cut.volume / cut.volume.shift(1).rolling(20).mean()
        pd.testing.assert_series_equal(SqueezeOI().signals(cut), full.iloc[: t + 1])


# ------------------------------------------------------------------ filters
def run(f, c=None, nifty=None, events=()):
    s = FnoStock("X", f, EMPTY, [pd.Timestamp(e) for e in events])
    return filtered_signals(SqueezeOI(), s, c or FuturesConfig(),
                            nifty if nifty is not None else pd.Series(dtype=float)).iloc[-1]


def test_only_stocks_in_fno_that_day_count():
    f = quiet_then(0.04)
    assert run(f) == 1
    assert run(f.assign(member=[True] * (len(f) - 1) + [False])) == 0


def test_minimum_traded_value():
    assert run(quiet_then(0.04).assign(turnover_cr=24.9)) == 0


def test_results_filter_is_off_by_default():
    f = quiet_then(0.04).assign(results_in=2.0)
    assert run(f) == 1
    assert run(f, FuturesConfig(skip_results_days=3)) == 0
    assert run(f, FuturesConfig(skip_results_days=1)) == 1


@pytest.mark.parametrize("move,rising,kept", [(0.04, True, 1), (0.04, False, 0),
                                              (-0.04, True, 0), (-0.04, False, -1)])
def test_nifty_filter_works_both_ways(move, rising, kept):
    f = quiet_then(move)
    line = np.linspace(100, 200, len(f))
    nifty = pd.Series(line if rising else line[::-1], index=f.index)
    assert run(f, FuturesConfig(nifty_dma=50), nifty) == kept


def test_a_demerger_in_the_lookback_blocks_signals():
    f = quiet_then(0.04)
    assert run(f, events=[f.index[-100]]) == 0
    assert run(f, events=[f.index[-160]]) == 1


# ------------------------------------------------------------------ the Signal
def test_short_signal_levels():
    f = quiet_then(-0.04)
    s = SqueezeOI().scan(f, ScanContext("X"))
    risk = 1.5 * f.atr14.iloc[-1]
    assert s.direction == "short" and s.entry_type == "open"
    assert s.stop == pytest.approx(s.entry_trigger + risk, abs=0.01)
    assert s.target1 == pytest.approx(s.entry_trigger - 2 * risk, abs=0.03)
    assert s.risk_per_share > 0 and s.to_dict()["direction"] == "short"


def test_registered_as_a_futures_strategy_and_the_old_squeeze_is_kept():
    assert [s.key for s in load_strategies(market="futures")][0] == "squeeze_oi"
    cash = {s.key for s in load_strategies(market="cash")}
    assert "bollinger_squeeze" in cash and "squeeze_oi" not in cash and len(cash) == 19
