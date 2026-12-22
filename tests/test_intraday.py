"""Day-trading section: levels, setups, intraday fills, status, alignment, schedule."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from backend import intraday as it

COST = 0.1


def day_bars(date: str, path: list[tuple[float, float, float, float]],
             start: str = "09:15") -> pd.DataFrame:
    """5-minute bars from (open, high, low, close) tuples starting at `start` IST."""
    idx = pd.date_range(f"{date} {start}", periods=len(path), freq="5min", tz=it.IST)
    cols = ["open", "high", "low", "close"]
    return pd.DataFrame(path, columns=cols, index=idx).assign(volume=1e5)


def flat_day(date: str, price: float = 100.0, n: int = 75) -> pd.DataFrame:
    return day_bars(date, [(price, price + 0.1, price - 0.1, price)] * n)


def test_cpr_levels():
    lv = it.cpr(110, 90, 105)
    assert lv["pivot"] == pytest.approx(305 / 3)
    assert lv["bc"] == pytest.approx(100) and lv["tc"] == pytest.approx(2 * 305 / 3 - 100)
    assert lv["r1"] == pytest.approx(2 * 305 / 3 - 90)
    assert lv["s1"] == pytest.approx(2 * 305 / 3 - 110)
    assert lv["width_pct"] == pytest.approx((lv["tc"] - lv["bc"]) / lv["pivot"] * 100)


def test_opening_range_uses_first_15_minutes_only():
    d = day_bars("2026-12-01", [(100, 101, 99.5, 100.5), (100.5, 102, 100, 101),
                                (101, 101.5, 98, 99), (99, 110, 90, 100)])
    op = it.opening(d)
    assert op == {"open": 100, "or_high": 102, "or_low": 98, "or_close": 99}


CTX_UP = {"trend": "up", "nr7": True, "inside": False, "atr_pct": 2.0}


def test_candidates_per_setup():
    op = {"open": 101.5, "or_high": 102.0, "or_low": 101.0, "or_close": 101.8}
    prev = {"high": 102.5, "low": 99.0, "close": 100.0}
    got = {c["setup"]: c for c in it.candidates_for_day(CTX_UP, op, prev)}
    assert set(got) == {"orb", "pdh_pdl", "gap_go"}  # CPR of (102.5, 99, 100) is wide
    assert got["orb"]["trigger"] == 102.0 and got["orb"]["stop"] == 101.0
    assert got["orb"]["target"] == pytest.approx(104.0)
    assert got["pdh_pdl"]["trigger"] == 102.5
    assert got["pdh_pdl"]["stop"] == pytest.approx(102.5 * (1 - 0.4 * 2.0 / 100))
    # a downtrend mirrors: short below the opening-range low
    down = it.candidates_for_day({**CTX_UP, "trend": "down"}, op, prev)
    assert {c["setup"] for c in down} == {"orb", "pdh_pdl"}
    assert all(c["side"] == -1 and c["target"] < c["trigger"] for c in down)
    assert it.candidates_for_day({**CTX_UP, "trend": "flat"}, op, prev) == []


def test_narrow_cpr_setup():
    prev = {"high": 100.2, "low": 99.8, "close": 100.0}  # CPR width ~0
    op = {"open": 100.5, "or_high": 100.8, "or_low": 100.3, "or_close": 100.6}
    ctx = {**CTX_UP, "nr7": False}
    assert "cpr" in {c["setup"] for c in it.candidates_for_day(ctx, op, prev)}
    op_below = {**op, "open": 99.5}  # long bias but opened below the CPR: no CPR trade
    assert "cpr" not in {c["setup"] for c in it.candidates_for_day(ctx, op_below, prev)}


PLAN = {"side": 1, "trigger": 102.0, "stop": 101.0, "target": 104.0}


def test_simulate_target_and_stop():
    opening = [(101.5, 102.0, 101.0, 101.8)] * 3
    entry = (101.8, 102.3, 101.7, 102.2)
    up = day_bars("2026-12-01", opening + [entry, (102.2, 104.5, 102.1, 104.2)])
    r = it.simulate(up, PLAN, COST)
    assert r["reason"] == "target" and r["fill"] == 102.0 and r["exit"] == 104.0
    assert r["ret_pct"] == pytest.approx((104 / 102 - 1) * 100 - COST)
    down = day_bars("2026-12-01", opening + [entry, (102.0, 102.1, 100.5, 100.8)])
    assert it.simulate(down, PLAN, COST)["reason"] == "stop"
    assert it.simulate(down, PLAN, COST)["exit"] == 101.0


def test_simulate_conservative_and_gap_fills():
    opening = [(101.5, 102.0, 101.0, 101.8)] * 3
    both = day_bars("2026-12-01", opening + [(101.5, 102.5, 100.9, 102.0)])  # entry bar hits stop
    assert it.simulate(both, PLAN, COST)["reason"] == "stop"
    gap = day_bars("2026-12-01", opening + [(102.6, 103.0, 102.5, 102.9)] * 2)
    assert it.simulate(gap, PLAN, COST)["fill"] == 102.6  # gapped past the trigger: fill at open


def test_time_exit_and_entry_cutoff():
    # enters at 09:30, drifts, closed at the 15:15 bar's open
    path = [(101.5, 102.0, 101.0, 101.8)] * 3 + [(101.9, 102.2, 101.8, 102.1)] + \
        [(102.1, 102.4, 101.9, 102.3)] * 71
    d = day_bars("2026-12-01", path)
    r = it.simulate(d, PLAN, COST)
    assert r["reason"] == "time" and r["exit"] == 102.1
    # trigger only reached after 14:30: no trade
    late = [(101.5, 102.0, 101.0, 101.8)] * 3 + [(101.5, 101.9, 101.2, 101.6)] * 63 + \
        [(101.9, 103.0, 101.8, 102.5)] * 9
    assert it.simulate(day_bars("2026-12-01", late), PLAN, COST) is None


def test_status_replay():
    opening = [(101.5, 102.0, 101.0, 101.8)] * 3
    assert it.intraday_status(day_bars("2026-12-01", opening + [(101.8, 101.9, 101.5, 101.7)]),
                              PLAN, COST)[0] == "waiting"
    assert it.intraday_status(day_bars("2026-12-01", opening + [(101.8, 102.3, 101.7, 102.2)]),
                              PLAN, COST)[:2] == ("open", 102.0)
    hit = it.intraday_status(day_bars("2026-12-01", opening + [(101.8, 102.3, 101.7, 102.2),
                                                               (102.2, 104.5, 102.1, 104.2)]),
                             PLAN, COST)
    assert hit == ("target hit", 102.0, 104.0)
    # a target touched on the entry bar itself is not counted (order inside the bar unknown)
    same_bar = day_bars("2026-12-01", opening + [(101.8, 104.5, 101.7, 104.2)])
    assert it.intraday_status(same_bar, PLAN, COST)[0] == "open"
    # crossed the trigger then reversed through the stop: not "waiting"
    rev = day_bars("2026-12-01", opening + [(101.8, 102.3, 101.7, 102.2), (102, 102, 100.5, 100.6)])
    assert it.intraday_status(rev, PLAN, COST)[0] == "stopped out"
    late = [(101.5, 102.0, 101.0, 101.8)] * 3 + [(101.5, 101.9, 101.2, 101.6)] * 67
    assert it.intraday_status(day_bars("2026-12-01", late), PLAN, COST)[0] == "no entry"


@pytest.mark.parametrize("when,mode", [
    ("2026-12-21 09:20", "plan"), ("2026-12-21 09:40", "morning"), ("2026-12-21 15:20", "morning"),
    ("2026-12-21 16:40", "plan"), ("2026-12-19 10:00", "plan"),  # Saturday
])
def test_auto_mode(when, mode):
    from zoneinfo import ZoneInfo

    t = dt.datetime.fromisoformat(when).replace(tzinfo=ZoneInfo(it.IST))
    assert it.auto_mode(t) == mode


def _daily(n=80, drift=0.004, seed=0):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.005, n)))
    idx = pd.bdate_range(end="2026-11-30", periods=n)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1e6}, index=idx)


def test_backtest_splits_by_alignment():
    """Two up-trending stocks in one sector break out every day while the Nifty rises
    (aligned) on day 1 and falls (not aligned) on day 2."""
    daily = {"AAA": _daily(seed=1), "BBB": _daily(seed=2)}
    bars = {}
    for s, d in daily.items():
        pdh = float(d.high.iloc[-1])
        days = []
        for date in ("2026-12-01", "2026-12-02"):
            o, hi = pdh * 0.999, pdh * 1.02
            path = [(o, o * 1.001, o * 0.999, o)] * 3 + [(o, pdh * 1.03, o * 0.998, hi)] + \
                [(hi, pdh * 1.03, pdh * 1.01, hi)] * 71
            days.append(day_bars(date, path))
        prev = day_bars("2026-11-30", [(float(d.close.iloc[-1]),) * 4] * 75)
        prev.loc[:, "high"] = pdh
        bars[s] = pd.concat([prev] + days)
    n_days = []
    for date, nd in (("2026-11-30", 0), ("2026-12-01", 1), ("2026-12-02", -1)):
        p = 20000 * (1 + 0.005 * nd)
        n_days.append(day_bars(date, [(20000, 20000, 20000, 20000)] * 2 + [(p, p, p, p)] * 73))
    bars[it.NIFTY] = pd.concat(n_days)
    out = it.backtest(bars, daily, {"AAA": "X", "BBB": "X"}, COST)
    pd_ = out["setups"]["pdh_pdl"]
    assert pd_["all"]["trades"] == 4
    assert pd_["aligned"]["trades"] == 2 and pd_["not_aligned"]["trades"] == 2
    assert out["all"]["all"]["trades"] >= 4


def test_market_context_bias():
    up = _daily(n=260, drift=0.003)
    assert it.market_context(up)["bias"] == "bullish"
    down = _daily(n=260, drift=-0.003)
    assert it.market_context(down)["bias"] == "bearish"
