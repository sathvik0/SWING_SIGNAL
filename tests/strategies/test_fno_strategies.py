"""Strategies 21-23, OI tags, the squeeze watchlist and the OI table."""

import json

import numpy as np
import pandas as pd
import pytest

from backend.core.config import AppConfig
from backend.data.fno_frame import FnoStock
from backend.fno_scan import build_watch, oi_row, squeeze_row
from backend.indicators.oi_tags import oi_tag, streak
from backend.strategies.common import frame
from backend.strategies.registry import load_strategies
from backend.strategies.s20_squeeze_oi import SqueezeOI
from backend.strategies.s21_oi_breakout import OIBreakout
from backend.strategies.s22_delivery_spike import DeliverySpike
from backend.strategies.s23_squeeze_delivery import SqueezeDelivery
from tests.strategies.test_squeeze_oi import EMPTY, make, noisy, quiet_then


def flat_then(close, oi=2.0, high=None, low=None, n=60) -> pd.DataFrame:
    """Flat at 100 (high 101, low 99), then one day."""
    c = np.full(n, 100.0)
    c[-1] = close
    f = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": c, "volume": 1e6},
                     index=pd.bdate_range("2024-01-01", periods=n))
    f.iloc[-1, 1] = high or max(101.0, close)
    f.iloc[-1, 2] = low or min(99.0, close)
    f = frame(f)
    f["oi_chg_pct"] = 0.0
    f.iloc[-1, f.columns.get_loc("oi_chg_pct")] = oi
    return f


# ------------------------------------------------------------------ 21
@pytest.mark.parametrize("close,oi,side", [
    (101.5, 2.0, 1), (98.5, 2.0, -1),
    (101.0, 2.0, 0),  # equal to the old high is not above it
    (100.8, 2.0, 0),  # up, but still inside the range
    (101.5, 0.9, 0), (98.5, -3.0, 0), (101.5, np.nan, 0),  # OI not up, or not known
    (101.5, 1.0, 1),
])
def test_oi_breakout(close, oi, side):
    assert OIBreakout().signals(flat_then(close, oi)).iloc[-1] == side


def test_oi_breakout_ignores_tiny_moves():
    f = flat_then(101.5)
    f.iloc[-2, f.columns.get_loc("close")] = 101.2  # now only 0.3% up on the day
    assert OIBreakout().signals(f).iloc[-1] == 0


def test_oi_breakout_uses_the_20_days_before_not_today_or_older():
    f = flat_then(101.5, high=110)
    assert OIBreakout().signals(f).iloc[-1] == 1  # today's own high does not count
    f.iloc[-21, f.columns.get_loc("high")] = 105  # the 20th day before does
    assert OIBreakout().signals(f).iloc[-1] == 0
    f = flat_then(101.5)
    f.iloc[-22, f.columns.get_loc("high")] = 105  # the 21st does not
    assert OIBreakout().signals(f).iloc[-1] == 1


# ------------------------------------------------------------------ 22
def spike(deliv_x=2.0, vol_x=1.5, close=100.75) -> pd.DataFrame:
    f = flat_then(close, high=101, low=100)
    f["deliv_x"], f["vol_x"], f["deliv_pct"] = deliv_x, vol_x, 60.0
    return f


@pytest.mark.parametrize("kw,side", [
    ({}, 1), ({"deliv_x": 1.99}, 0), ({"vol_x": 1.0}, 0), ({"vol_x": 1.01}, 1),
    ({"close": 100.74}, 0), ({"deliv_x": np.nan}, 0),
])
def test_delivery_spike(kw, side):
    assert DeliverySpike().signals(spike(**kw)).iloc[-1] == side


def test_a_day_without_a_range_is_not_a_spike():
    f = spike()
    f.loc[f.index[-1], ["open", "high", "low", "close"]] = 100.0
    assert DeliverySpike().signals(f).iloc[-1] == 0


# ------------------------------------------------------------------ 23
@pytest.mark.parametrize("move,deliv_x,side", [(0.04, 2.0, 1), (0.04, 1.9, 0), (-0.04, 3.0, 0)])
def test_squeeze_delivery_is_strategy_20s_buy_with_a_delivery_spike(move, deliv_x, side):
    f = quiet_then(move).assign(deliv_x=deliv_x)
    assert SqueezeDelivery().signals(f).iloc[-1] == side


def test_squeeze_delivery_keeps_strategy_20s_settings():
    p, q = SqueezeOI.default_params, SqueezeDelivery.default_params
    assert {k: q[k] for k in p} == p and set(q) - set(p) == {"min_deliv_x"}


# ------------------------------------------------------------------ all of them
@pytest.mark.parametrize("strat", load_strategies(market="futures"), ids=lambda s: s.key)
def test_no_lookahead(strat):
    """Cutting the data after day T changes no signal up to T."""
    f = noisy(seed=24)
    rng = np.random.default_rng(1)
    raw = f[["open", "high", "low", "close", "volume", "oi_chg_pct"]].assign(
        high=f["close"] * rng.uniform(1, 1.01, len(f)),
        low=f["close"] * rng.uniform(0.98, 1, len(f)),
        deliv_pct=np.where(rng.random(len(f)) < 0.1, 70, rng.uniform(10, 30, len(f))))

    def build(x):
        g = frame(x.copy())
        for a, b in (("volume", "vol_x"), ("deliv_pct", "deliv_x")):
            g[b] = g[a] / g[a].shift(1).rolling(20).mean()
        return g

    full = strat.signals(build(raw))
    fired = np.flatnonzero(full.to_numpy())
    if strat.key in ("oi_breakout", "delivery_spike"):
        assert len(fired) > 3
    for t in [*fired[:5], 200, 333, 500]:
        pd.testing.assert_series_equal(strat.signals(build(raw.iloc[: t + 1])),
                                       full.iloc[: t + 1])


def test_four_futures_strategies_in_order():
    s = load_strategies(market="futures")
    assert [(x.number, x.key) for x in s] == [
        (20, "squeeze_oi"), (21, "oi_breakout"), (22, "delivery_spike"), (23, "squeeze_delivery")]


# ------------------------------------------------------------------ tags
def test_tags():
    p = pd.Series([1, -1, 1, -1, 0.4, 1, 0.5, np.nan, 1])
    o = pd.Series([2, 2, -2, -2, 5, 0.9, 1.0, 2, np.nan])
    assert oi_tag(p, o).tolist() == [
        "long_buildup", "short_buildup", "short_covering", "long_unwinding", "neutral",
        "neutral", "long_buildup", None, None]


def test_streak():
    assert streak(pd.Series(["a", "b", "b", "b"], dtype=object)) == 3
    assert streak(pd.Series(["a", "a"], dtype=object)) == 2
    assert streak(pd.Series(["a", None], dtype=object)) == 0


def test_oi_row():
    f = quiet_then(0.04, oi=10.0)
    f.iloc[-5:-1, f.columns.get_loc("oi_chg_pct")] = 10.0
    r = oi_row(FnoStock("X", f, EMPTY, []), AppConfig())
    assert r["tag"] == "long_buildup" and r["tag_days"] == 1 and r["chg_pct"] == 4.0
    assert r["oi_5d_pct"] == pytest.approx((1.1**5 - 1) * 100, abs=0.01)
    f.iloc[-3, f.columns.get_loc("oi_chg_pct")] = np.nan  # one unknown day: no 5-day figure
    r = oi_row(FnoStock("X", f, EMPTY, []), AppConfig())
    assert r["oi_5d_pct"] is None and "NaN" not in json.dumps(r)


# ------------------------------------------------------------------ squeeze watchlist
def watch(f, events=()):
    return squeeze_row(SqueezeOI(), FnoStock("X", f, EMPTY, [pd.Timestamp(e) for e in events]))


def test_a_quiet_stock_is_on_the_watchlist_until_it_triggers():
    f = quiet_then(0.04)
    before = watch(f.iloc[:-1])
    assert before["place"] == "inside" and before["sessions_left"] == 5
    assert before["lower"] < f.close.iloc[-2] < before["upper"]
    assert before["to_upper_pct"] > 0 > before["to_lower_pct"]
    assert SqueezeOI().signals(f).iloc[-1] == 1 and watch(f) is None  # triggered


def test_a_break_without_volume_stays_on_the_list_as_above():
    r = watch(quiet_then(0.04, vol=1.2e6))
    assert r is not None and r["place"] == "above" and r["sessions_left"] < 5


def test_every_listed_stock_could_trigger_the_next_day():
    """sessions_left counts the days on which strategy 20 still accepts the squeeze."""
    base = quiet_then(0.0001, quiet=10)
    c = base.close.to_numpy()
    calm = np.r_[c, c[-1] * np.array([1.05, 0.96, 1.05, 0.96, 1.05, 0.96, 1.05])]
    seen = []
    for k in range(len(c), len(calm)):
        r = watch(make(calm[:k]))
        nxt = make(np.r_[calm[:k], calm[k - 1] * 1.0])
        accepted = bool(SqueezeOI()._parts(nxt)[1].iloc[-1])
        assert (r is not None) == accepted
        seen.append(r and r["sessions_left"])
    left = [x for x in seen if x]
    assert left == sorted(left, reverse=True) and seen[-1] is None


def test_demergers_and_stocks_outside_fno_are_not_listed():
    f = quiet_then(0.04).iloc[:-1]
    assert watch(f, events=[f.index[-100]]) is None
    assert watch(f.assign(member=False)) is None


def test_build_watch_marks_bans_and_picks_and_skips_stale_stocks():
    a, b = quiet_then(0.04).iloc[:-1], quiet_then(0.04)
    stocks = {"A": FnoStock("A", a, EMPTY, []), "OLD": FnoStock("OLD", b.iloc[:-5], EMPTY, [])}
    info = pd.DataFrame({"name": ["A Ltd"], "industry": ["Power"]}, index=["A"])
    w = build_watch(stocks, a.index[-1], AppConfig(), [SqueezeOI()], {"A"}, info,
                    {"A": ["oi_breakout"]})
    assert [x["symbol"] for x in w["stocks"]] == ["A"] == [x["symbol"] for x in w["squeeze"]]
    assert w["stocks"][0]["banned"] and w["stocks"][0]["picked"] == ["oi_breakout"]
    assert w["stocks"][0]["sector"] == "Power"
