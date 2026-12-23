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
    entry = (101.8, 102.3, 101.7, 102.2)

    def status(path):
        st, res = it.intraday_status(day_bars("2026-12-01", opening + path), PLAN, COST)
        return st, (res["fill"] if res else None), (None if not res or res["open"] else res["exit"])

    assert status([(101.8, 101.9, 101.5, 101.7)])[0] == "waiting"
    assert status([entry]) == ("open", 102.0, None)
    assert status([entry, (102.2, 104.5, 102.1, 104.2)]) == ("T2 hit", 102.0, 104.0)
    # past T1 (103 = 1R) but not T2: still open, flagged
    assert status([entry, (102.2, 103.4, 102.1, 103.2)])[0] == "open, past T1"
    # a target touched on the entry bar itself is not counted (order inside the bar unknown)
    assert status([(101.8, 104.5, 101.7, 104.2)])[0] == "open"
    # crossed the trigger then reversed through the stop: not "waiting"
    assert status([entry, (102, 102, 100.5, 100.6)])[0] == "stopped out"
    late = [(101.5, 101.9, 101.2, 101.6)] * 67
    assert status(late)[0] == "no entry"


def test_t1_reference_and_optional_partial():
    opening = [(101.5, 102.0, 101.0, 101.8)] * 3
    entry = (101.8, 102.3, 101.7, 102.2)
    # reaches T1 (103) at 09:35, comes back through the stop (101) at 09:40
    d = day_bars("2026-12-01", opening + [entry, (102.2, 103.2, 102.1, 103.0),
                                          (103.0, 103.0, 100.8, 100.9)])
    plan = {**PLAN, "target1": 103.0}
    full = it.simulate(d, plan, COST)  # default: T1 is only a reference
    assert full["t1_hit"] and full["t1_time"] == "09:35" and not full["t1_booked"]
    assert full["reason"] == "stop" and full["exit"] == 101.0
    part = it.simulate(d, plan, COST, p={**it.PARAMS, "t1_pct": 50.0})  # book half at T1
    assert part["t1_booked"] and part["reason"] == "breakeven" and part["exit"] == 102.0
    gross = 0.5 * (103 / 102 - 1) * 100 + 0.5 * 0.0
    assert part["ret_pct"] == pytest.approx(gross - COST)
    assert part["r"] > full["r"]  # here booking helped; on average it did not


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


# ------------------------------------------------------------------ time of day
@pytest.mark.parametrize("t,win,phase", [
    ("09:20", None, "opening"), ("09:30", "09:30-10:30", "entries"),
    ("11:59", "10:30-12:00", "entries"), ("13:29", "12:00-13:30", "entries"),
    ("13:30", "13:30-14:30", "manage"), ("14:00", "13:30-14:30", "manage"),
    ("14:45", None, "manage"), ("15:15", None, "closed"),
])
def test_windows_and_phases(t, win, phase):
    tt = dt.time.fromisoformat(t)
    assert it.window_of(tt) == win and it.window_of(t) == win
    assert it.phase_of(tt) == phase


def _bt(setup_n, pooled_n, setup_r=0.2, pooled_r=0.05):
    w = "10:30-12:00"
    st = {"trades": setup_n, "avg_r": setup_r}
    pool = {"trades": pooled_n, "avg_r": pooled_r}
    return {"by_window": {"orb": {"aligned": {w: st}}, "all": {"aligned": {w: pool},
                                                               "not_aligned": {w: {}}}}}


def test_edge_for_uses_setup_then_pooled():
    w = "10:30-12:00"
    assert it.edge_for(_bt(40, 300), "orb", True, w)[::2] == (0.2, "setup")
    assert it.edge_for(_bt(10, 300), "orb", True, w)[::2] == (0.05, "all setups")
    assert it.edge_for(_bt(10, 12), "orb", True, w)[::2] == (None, "too few trades")
    assert it.edge_for(_bt(40, 300), "orb", True, None)[0] is None
    assert it.edge_for(None, "orb", True, w)[0] is None


def _live(until: str, based_on: str = "2026-12-21"):
    """A stock in an uptrend (NR7 yesterday) breaking its opening range at 09:45, with the
    Nifty up; data up to `until`."""
    prev = day_bars("2026-12-21", [(100, 100.5, 99.5, 100)] * 75)
    up = [(101, 101.5, 100.8, 101.2)] * 3 + [(101.2, 101.4, 101.0, 101.3)] * 3 + \
        [(101.3, 102.0, 101.2, 101.9)] + [(101.9, 102.1, 101.7, 101.9)] * 68
    today = day_bars("2026-12-22", up)
    n_prev = day_bars("2026-12-21", [(20000, 20010, 19990, 20000)] * 75)
    n_today = day_bars("2026-12-22", [(20050, 20080, 20040, 20060)] * 75)
    cut = pd.Timestamp(f"2026-12-22 {until}", tz=it.IST)
    bars = {"AAA": pd.concat([prev, today[today.index < cut]]),
            it.NIFTY: pd.concat([n_prev, n_today[n_today.index < cut]])}
    plan = {"market": {"close": 20000}, "sector_of": {"AAA": "X"}, "based_on": based_on,
            "pdc_all": {}, "watchlist": [{
                "symbol": "AAA", "name": "A", "sector": "X", "sector_supports": True,
                "side": 1, "trend": "up", "setups": ["orb", "gap_go"], "nr7": True,
                "inside": False, "atr_pct": 2.0,
                "levels": {"pdh": 100.5, "pdl": 99.5, "pdc": 100.0}}]}
    win = {w: {"trades": 100, "avg_r": 0.1} for w in ("09:30-10:30", "10:30-12:00",
                                                     "12:00-13:30", "13:30-14:30")}
    bt = {"by_window": {"all": {"aligned": win, "not_aligned": win}}}
    return it.morning_update(plan, bars, bt, COST)


def test_live_update_follows_the_clock():
    early = _live("09:40")  # before the breakout: waiting, on the shortlist
    assert early["phase"] == "entries" and early["window"] == "09:30-10:30"
    assert [x["symbol"] for x in early["shortlist"]] == ["AAA"] and early["triggered"] == []
    assert early["minutes_to_cutoff"] == 13 * 60 + 30 - (9 * 60 + 40)  # data to 09:40
    assert early["prev_session"] == "2026-12-21" and early["plan_stale"] is False
    mid = _live("11:00")  # triggered at 09:45: moves to the triggered list with its P&L
    assert mid["shortlist"] == [] and mid["triggered"][0]["entry_time"] == "09:45"
    assert mid["triggered"][0]["status"] == "open" and mid["triggered"][0]["pnl_r"] is not None
    late = _live("14:00")  # after 13:30: no new entries, manage only
    assert late["phase"] == "manage" and late["shortlist"] == [] and late["others"] == []
    assert late["minutes_to_exit"] == 15 * 60 + 15 - (14 * 60 + 0)
    assert not late["triggered"][0]["after_cutoff"]


def test_stale_daily_data_is_flagged():
    assert _live("11:00", based_on="2026-12-18")["plan_stale"] is True
