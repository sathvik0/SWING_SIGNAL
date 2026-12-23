"""Day-trading section: levels, setups, fills, live states, alignment, verdicts, alerts."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from backend import alerts
from backend import intraday as it
from backend import intraday_setups as su

COST = 0.1
D = "2026-12-22"
FLAT = (101.5, 101.9, 101.2, 101.6)
OPENING = [(101.5, 102.0, 101.0, 101.8)] * 3  # opening range 101-102


def day_bars(date: str, path, start: str = "09:15", volume: float = 1e5) -> pd.DataFrame:
    """5-minute bars from (open, high, low, close) tuples starting at `start` IST."""
    idx = pd.date_range(f"{date} {start}", periods=len(path), freq="5min", tz=it.IST)
    return pd.DataFrame(path, columns=["open", "high", "low", "close"],
                        index=idx).assign(volume=volume)


def day(path) -> su.Day:
    return su.Day(day_bars(D, path))


def stop_plan(**kw):
    return {"setup": "orb", "side": 1, "type": "stop", "trigger": 102.0, "stop": 101.0,
            "target1": 103.0, "target": 104.0, "armed": dt.time(9, 30),
            "start": dt.time(9, 45), **kw}


# ------------------------------------------------------------------ levels
def test_cpr_levels():
    lv = su.cpr(110, 90, 105)
    assert lv["pivot"] == pytest.approx(305 / 3)
    assert lv["bc"] == pytest.approx(100) and lv["tc"] == pytest.approx(2 * 305 / 3 - 100)
    assert lv["width_pct"] == pytest.approx((lv["tc"] - lv["bc"]) / lv["pivot"] * 100)


def test_opening_range_uses_first_15_minutes_only():
    d = day([(100, 101, 99.5, 100.5), (100.5, 102, 100, 101), (101, 101.5, 98, 99),
             (99, 110, 90, 100)])
    assert su.opening(d) == {"open": 100, "or_high": 102, "or_low": 98, "or_close": 99}
    assert su.opening(day([(100, 101, 99, 100)] * 2)) is None


def test_vwap_is_volume_weighted():
    b = day_bars(D, [(100, 100, 100, 100), (110, 110, 110, 110)])
    b["volume"] = [300, 100]
    assert su.Day(b).vwap.tolist() == pytest.approx([100, 102.5])


# ------------------------------------------------------------------ setups
CTX = {"trend": "up", "nr7": True, "inside": False, "atr_pct": 2.0}
PREV = {"high": 102.5, "low": 99.0, "close": 100.0}


def plans(path, ctx=CTX, prev=PREV):
    return {x["setup"]: x for x in su.plans_for_day(ctx, prev, day(path))}


def test_opening_setups_and_levels():
    got = plans(OPENING)
    assert set(got) == {"orb", "pdh_pdl", "gap_go"}
    assert (got["orb"]["trigger"], got["orb"]["stop"], got["orb"]["target"]) == (102, 101, 104)
    assert got["pdh_pdl"]["stop"] == pytest.approx(102.5 * (1 - 0.4 * 2.0 / 100))
    down = plans(OPENING, {**CTX, "trend": "down"})
    assert set(down) == {"orb", "pdh_pdl"}
    assert all(x["side"] == -1 and x["target"] < x["trigger"] < x["stop"]
               for x in down.values())
    assert plans(OPENING, {**CTX, "trend": "flat"}) == {}


def test_narrow_cpr():
    prev = {"high": 100.2, "low": 99.8, "close": 100.0}
    ctx = {**CTX, "nr7": False}
    assert "cpr" in plans([(100.5, 100.9, 100.3, 100.6)] * 3, ctx, prev)
    assert "cpr" not in plans([(99.5, 99.9, 99.3, 99.6)] * 3, ctx, prev)  # wrong side


def test_first_hour_needs_the_whole_hour():
    bar = (100.2, 101.0, 100.0, 100.5)
    assert "first_hour" not in plans([bar] * 11)
    p = plans([bar] * 12)["first_hour"]
    assert p["trigger"] == 101.0 and p["stop"] == pytest.approx(100.5)


def test_gap_fill_targets_yesterdays_close():
    prev = {"high": 100.5, "low": 98, "close": 100.0}  # opens +1.8%, first 15 min fall
    p = plans([(101.8, 101.9, 101.3, 101.3)] * 3, {**CTX, "trend": "flat"}, prev)["gap_fill"]
    assert p["side"] == -1 and p["trigger"] == 101.3 and p["target"] == 100.0


def test_vwap_pullback_and_no_lookahead():
    path = [(100 + i * 0.3, 100.5 + i * 0.3, 99.9 + i * 0.3, 100.4 + i * 0.3)
            for i in range(9)]
    dip = (102.0, 102.6, 100.9, 102.5)  # touches VWAP (~101.3) and closes back above
    p = plans([*path, dip])["vwap_pullback"]
    assert p["side"] == 1 and p["sig"] == 9 and p["trigger"] == 102.5
    assert p["sig_time"] == "10:05" and p["stop"] == pytest.approx(100.9 - 0.1 * 2)
    assert "vwap_pullback" not in plans(path)


def test_failed_breakout_trades_back_into_the_range():
    path = [*OPENING, FLAT, FLAT, FLAT, (101.8, 102.6, 101.7, 102.4), (102.4, 102.5, 101.7,
                                                                      101.9)]
    p = plans(path, {**CTX, "trend": "down"})
    # reward to the other side of the range must be at least the risk
    assert p["orb_fail"]["side"] == -1 and p["orb_fail"]["target"] == 101.0
    assert p["orb_fail"]["stop"] == pytest.approx(102.6 + 0.05 * 2)
    assert "orb_fail" not in plans(path)  # the daily uptrend supports the break


def test_liquidity_sweep_of_yesterdays_high_and_low():
    # opens inside 99-102.5, runs to 103 and closes back inside
    up = [*OPENING, FLAT, FLAT, FLAT, (101.8, 103.0, 101.7, 102.8), (102.8, 102.9, 102.0, 102.1)]
    flat = {**CTX, "trend": "flat"}
    p = plans(up, flat)["liquidity_sweep"]
    assert p["side"] == -1 and p["trigger"] == 102.1 and p["sig"] == 7
    assert p["stop"] == pytest.approx(103.0 + 0.05 * 2)
    assert p["target"] == pytest.approx(102.1 - 2 * (103.1 - 102.1))
    assert "liquidity_sweep" not in plans(up)  # the daily uptrend supports the break
    assert "liquidity_sweep" not in plans(up[:7], flat)  # not back inside yet
    # held above yesterday's high for more than 30 minutes: a breakout, not a sweep
    held = [*up[:7], *[(102.8, 103.0, 102.6, 102.8)] * 6, up[7]]
    assert "liquidity_sweep" not in plans(held, flat)
    # opened above yesterday's high: nothing to sweep
    assert "liquidity_sweep" not in plans(up, flat, {**PREV, "high": 101.4})
    # the mirror image, buying a sweep of yesterday's low
    down = [(203.5 - o, 203.5 - lo, 203.5 - h, 203.5 - c) for o, h, lo, c in up]
    q = plans(down, CTX, {"high": 104.5, "low": 101.0, "close": 103.5})["liquidity_sweep"]
    assert q["side"] == 1 and q["trigger"] == pytest.approx(101.4)
    assert q["stop"] == pytest.approx(100.5 - 0.05 * 2.07)


def test_vwap_fade_targets_vwap():
    path = [(100, 100.2, 99.9, 100)] * 8 + [(100, 101.2, 100, 101.1), (101.1, 102.4, 101, 102.3),
                                            (102.3, 102.5, 100.9, 101.6)]
    path[-1] = (102.3, 102.5, 101.9, 101.9)
    path.append((101.9, 102.0, 101.7, 101.8))
    p = plans(path, {**CTX, "trend": "up"}, {"high": 105, "low": 99, "close": 100})
    f = p["vwap_fade"]
    d = day(path)
    assert f["side"] == -1 and f["target"] == pytest.approx(d.vwap[f["sig"]])
    assert f["stop"] == pytest.approx(102.5 + 0.05 * 2)


def test_supertrend_flip_with_the_daily_trend():
    path = [(100 - i * 0.1, 100.1 - i * 0.1, 99.8 - i * 0.1, 99.9 - i * 0.1)
            for i in range(20)] + [(98.2, 101.2, 98.2, 101.0)]
    d = day(path)
    d.st_dir = np.array([-1.0] * 20 + [1.0])
    d.st_line = np.array([101.0] * 20 + [99.8])
    got = {x["setup"]: x for x in su.plans_for_day(CTX, PREV, d)}
    assert got["supertrend_5m"]["stop"] == 99.8 and got["supertrend_5m"]["sig"] == 20
    down = {x["setup"] for x in su.plans_for_day({**CTX, "trend": "down"}, PREV, d)}
    assert "supertrend_5m" not in down


def test_every_plan_is_unchanged_by_later_bars():
    """No lookahead: a plan seen at bar i is identical once the rest of the day is known."""
    rng = np.random.default_rng(5)
    seen = 0
    for k in range(12):
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.0025, 150)))
        o = np.r_[c[0], c[:-1]]
        path = [(a, max(a, b) * 1.001, min(a, b) * 0.999, b) for a, b in zip(o, c, strict=True)]
        bars = pd.concat([day_bars("2026-12-21", path[:75]), day_bars(D, path[75:])])
        prev = {"high": bars.high[:75].max(), "low": bars.low[:75].min(), "close": c[74]}
        ctx = {**CTX, "trend": ("up", "down", "flat")[k % 3]}
        today = dt.date.fromisoformat(D)
        full = {x["setup"]: x for x in su.plans_for_day(ctx, prev,
                                                        su.split_days(bars, today)[today])}
        for n in (12, 25, 40, 55):
            part = su.plans_for_day(ctx, prev, su.split_days(bars[:75 + n], today)[today])
            for x in part:
                assert full[x["setup"]] == x
                seen += 1
    assert seen > 40


# ------------------------------------------------------------------ simulator
ENTRY = (101.8, 102.2, 101.7, 102.1)


def test_target_stop_and_costs():
    pre = OPENING + [FLAT] * 3
    r = su.simulate(day(pre + [ENTRY, (102.2, 104.5, 102.1, 104.2)]), stop_plan(), COST)
    assert (r["state"], r["fill"], r["exit"], r["entry_time"]) == ("target", 102, 104, "09:45")
    assert r["ret_pct"] == pytest.approx((104 / 102 - 1) * 100 - COST)
    assert r["r"] == pytest.approx(2 - COST / 100 * 102)
    r = su.simulate(day(pre + [ENTRY, (102.0, 102.1, 100.5, 100.8)]), stop_plan(), COST)
    assert r["state"] == "stop" and r["exit"] == 101.0
    r = su.simulate(day(pre + [ENTRY, (100.4, 100.6, 100.2, 100.5)]), stop_plan(), COST)
    assert r["exit"] == 100.4  # opened through the stop


def test_entry_bar_is_conservative():
    pre = OPENING + [FLAT] * 3
    both = su.simulate(day([*pre, (101.5, 104.5, 100.9, 102.0)]), stop_plan(), COST)
    assert both["state"] == "stop"
    up = su.simulate(day([*pre, (101.8, 104.5, 101.7, 104.2)]), stop_plan(), COST)
    assert up["state"] == "open"  # target on the entry bar itself is not counted


def test_untakeable_trades_are_missed():
    early = su.simulate(day([*OPENING, ENTRY, *[FLAT] * 5]), stop_plan(), COST)
    assert early["state"] == "missed" and "before you could act" in early["why"]
    jump = su.simulate(day([*OPENING, *[FLAT] * 3, (102.4, 103, 102.3, 102.8)]), stop_plan(),
                       COST)
    assert jump["state"] == "missed" and "jumped" in jump["why"]
    small = su.simulate(day([*OPENING, *[FLAT] * 3, (102.2, 103, 102.1, 102.8)]), stop_plan(),
                        COST)
    assert small["fill"] == 102.2


def test_cutoff_and_time_exit():
    n_1330 = 51
    late = day([*OPENING, *[FLAT] * (n_1330 - 3), (101.9, 103, 101.8, 102.5)])
    assert su.simulate(late, stop_plan(), COST)["state"] == "none"
    drift = day([*OPENING, *[FLAT] * 3, ENTRY, *[(102.1, 102.4, 101.9, 102.3)] * 68])
    r = su.simulate(drift, stop_plan(), COST)
    assert (r["state"], r["exit"], r["exit_time"]) == ("time", 102.1, "15:15")


def test_signal_entry_waits_one_full_bar():
    p = stop_plan(type="signal", sig=5, sig_time="09:45")
    pre = [*OPENING, *[FLAT] * 3]
    assert su.simulate(day(pre), p, COST)["state"] == "wait"
    assert su.simulate(day([*pre, ENTRY]), p, COST)["state"] == "wait"
    r = su.simulate(day([*pre, ENTRY, (102.1, 102.3, 102.0, 102.2)]), p, COST)
    assert r["fill"] == 102.1 and r["entry_time"] == "09:50"
    hit = su.simulate(day([*pre, (101.8, 102, 100.9, 101.5), FLAT]), p, COST)
    assert hit["state"] == "missed" and "SL" in hit["why"]


def test_short_mirrors_long():
    m = [tuple(204 - x for x in (o, lo, h, c)) for o, h, lo, c in
         [*OPENING, *[FLAT] * 3, ENTRY, (102.2, 104.5, 102.1, 104.2)]]
    p = stop_plan(side=-1, trigger=102.0, stop=103.0, target1=101.0, target=100.0)
    r = su.simulate(day(m), p, COST)
    assert r["state"] == "target" and r["r"] == pytest.approx(2 - COST / 100 * 102)


# ------------------------------------------------------------------ evidence
def rows(vals, start="2026-10-01"):
    days = pd.bdate_range(start, periods=len(vals)).strftime("%Y-%m-%d")
    return [{"date": d, "r": v, "ret_pct": v, "state": "target" if v > 0 else "stop"}
            for d, v in zip(days, vals, strict=True)]


def test_verdicts():
    good = rows([0.5, -0.2] * 20)
    split = good[20]["date"]
    assert it.stats(good, split)["verdict"] == "promising"
    assert it.stats(rows([-0.5, 0.2] * 20), split)["verdict"] == "losing"
    assert it.stats(rows([0.8] * 20 + [-0.2] * 20), split)["verdict"] == "mixed"
    assert it.stats(good[:20], split)["verdict"] == "few"
    # 200 winners on one day do not outweigh many losing days
    one_day = rows([-0.1] * 39) + [{**good[0], "date": "2026-10-01"}] * 200
    s = it.stats(one_day, split)
    assert s["avg_r"] > 0 and s["day_avg_r"] < 0 and s["verdict"] != "promising"


def _daily(n=260, drift=0.002):
    c = 100 * np.exp(np.arange(n) * drift)
    idx = pd.bdate_range(end="2026-12-21", periods=n)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1e6}, index=idx)


def test_market_context_bias():
    assert it.market_context(_daily(drift=0.003))["bias"] == "bullish"
    assert it.market_context(_daily(drift=-0.003))["bias"] == "bearish"


def _bars(until="15:30", nifty=20060, breakout=True):
    prev = day_bars("2026-12-21", [(100, 100.5, 99.5, 100)] * 75)
    after = [(101.8, 102.2, 101.7, 102.1)] * 69 if breakout else [FLAT] * 69
    today = day_bars(D, [*OPENING, *[FLAT] * 3, *after])
    n_prev = day_bars("2026-12-21", [(20000, 20010, 19990, 20000)] * 75)
    n_today = day_bars(D, [(nifty,) * 4] * 75)
    cut = pd.Timestamp(f"{D} {until}", tz=it.IST)
    return {"AAA": pd.concat([prev, today[today.index < cut]]),
            it.NIFTY: pd.concat([n_prev, n_today[n_today.index < cut]])}


def test_alignment_uses_only_the_bar_before_entry():
    b = _bars()
    m = it.Moves(b, {"AAA": "X"})
    n, s = m.at("X", pd.Timestamp(f"{D} 09:40", tz=it.IST))
    assert n == pytest.approx(0.3) and s == pytest.approx(1.6)
    assert it.is_aligned(1, n, s) and not it.is_aligned(-1, n, s)
    assert not it.is_aligned(1, -0.1, s) and not it.is_aligned(1, None, s)


def test_backtest_counts_and_drops_an_unfinished_day():
    daily = {"AAA": _daily()}
    out = it.backtest(_bars(), daily, {"AAA": "X"}, COST)
    assert out["days"] == 1 and out["setups"]["gap_go"]["aligned"]["trades"] == 1
    against = it.backtest(_bars(nifty=19900), daily, {"AAA": "X"}, COST)
    assert against["setups"]["gap_go"]["not_aligned"]["trades"] == 1
    assert it.backtest(_bars("11:00"), daily, {"AAA": "X"}, COST)["days"] == 0


# ------------------------------------------------------------------ live
GOOD = {"trades": 90, "days": 40, "avg_r": 0.2, "win_rate": 50, "verdict": "promising"}
BAD = {**GOOD, "avg_r": -0.1, "verdict": "losing"}


def live(at: str, based_on="2026-12-21", ev=GOOD, **kw):
    now = dt.datetime.fromisoformat(f"{D}T{at}:00").replace(tzinfo=it.ZoneInfo(it.IST))
    plan = {"based_on": based_on, "sector_of": {"AAA": "X"}, "names": {"AAA": "A Ltd"},
            "ctx_all": {"AAA": {**CTX, "prev": PREV}}}
    bt = {"setups": {k: {"aligned": ev, "not_aligned": BAD} for k in su.SETUPS}}
    return it.live_update(plan, _bars(at, **kw), bt, COST, now)


def one(out, setup="orb"):
    return next(x for x in out["ideas"] if x["setup"] == setup)


def test_live_states_follow_the_clock():
    assert live("09:25") is None
    a = live("09:40")
    assert a["phase"] == "opening" and one(a)["state"] == "wait" and len(a["best"]) == 1
    b = live("09:52")  # triggered in the 09:45 bar, price still near: can be taken
    assert b["phase"] == "entries" and one(b)["state"] == "enter" and one(b)["fill"] == 102.0
    c = live("11:00")
    assert one(c)["state"] == "active" and c["best"] == []
    assert one(c)["pnl_pct"] == pytest.approx((102.1 / 102 - 1) * 100 - COST, abs=1e-3)
    d = live("14:00", breakout=False)
    assert d["phase"] == "manage" and one(d)["state"] == "expired" and d["best"] == []
    assert a["prev_session"] == "2026-12-21" and not a["plan_stale"]
    assert live("11:00", based_on="2026-12-18")["plan_stale"]


def test_only_passing_ideas_reach_the_top():
    assert live("09:40", ev=BAD)["best"] == []  # the setup loses
    assert live("09:40", nifty=19900)["best"] == []  # against the market
    x = one(live("09:40"))
    assert x["passes"] and x["also"] == ["cpr", "gap_go"] and x["reward_r"] == 2.0


def test_a_split_does_not_move_its_sector():
    b = _bars()
    split = b["AAA"].copy()
    today = split.index.date == dt.date.fromisoformat(D)
    split.loc[today, ["open", "high", "low", "close"]] /= 4  # 1:4 split, unadjusted
    m = it.Moves({**b, "SPLIT": split}, {"AAA": "X", "SPLIT": "X"})
    assert m.at("X", pd.Timestamp(f"{D} 09:40", tz=it.IST))[1] == pytest.approx(1.6)


def test_nothing_is_recommended_on_stale_daily_data():
    assert live("09:40")["best"] and live("09:40", based_on="2026-12-18")["best"] == []


def test_unfinished_bar_only_moves_the_last_price():
    out = live("09:47")  # the 09:45 bar has broken out but has not closed
    assert one(out)["state"] == "wait" and one(out)["last"] == 102.1


def test_phases():
    for t, want in (("09:44", "opening"), ("09:45", "entries"), ("13:30", "manage"),
                    ("15:15", "closed")):
        assert it.phase_of(dt.time.fromisoformat(t)) == want


@pytest.mark.parametrize("when,mode", [
    ("2026-12-22 09:29", "plan"), ("2026-12-22 09:35", "morning"),
    ("2026-12-22 15:31", "plan"), ("2026-12-20 11:00", "plan")])
def test_auto_mode(when, mode):
    assert it.auto_mode(dt.datetime.fromisoformat(when)) == mode


# ------------------------------------------------------------------ alerts
def idea(state, fill=None, **kw):
    return {"symbol": "AAA", "setup": "orb", "side": "long", "state": state, "fill": fill,
            "entry": 102.0, "stop": 101.0, "target": 104.0, "exit": None, "pnl_pct": None, **kw}


def test_alert_once_per_change():
    best = ["AAA|orb"]
    seen, m = alerts.new_events({}, {"best": best, "ideas": [idea("wait")]})
    assert len(m) == 1 and "New idea: Buy AAA above 102.00" in m[0]
    seen, m = alerts.new_events(seen, {"best": best, "ideas": [idea("wait")]})
    assert m == []
    seen, m = alerts.new_events(seen, {"best": [], "ideas": [idea("active", 102.0)]})
    assert "Entry reached" in m[0]
    done = idea("target", 102.0, exit=104.0, pnl_pct=1.86)
    seen, m = alerts.new_events(seen, {"best": [], "ideas": [done]})
    assert "Target hit: AAA at 104.00 (+1.86%)" in m[0]
    assert alerts.new_events(seen, {"best": [], "ideas": [done]})[1] == []


def test_ideas_that_do_not_pass_are_never_announced():
    for x in (idea("wait"), idea("active", 102.0), idea("stopped", 102.0, exit=101.0)):
        assert alerts.new_events({}, {"best": [], "ideas": [x]})[1] == []


def test_notify_retries_after_a_failed_send(tmp_path, monkeypatch):
    f = tmp_path / "alerts.json"
    lv = {"date": D, "as_of": "10:00", "best": ["AAA|orb"], "ideas": [idea("wait")]}
    assert alerts.notify(lv, f) == 0  # not configured
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    sent = []
    monkeypatch.setattr(alerts, "send_telegram", lambda t: False)
    assert alerts.notify(lv, f) == 0 and not f.exists()
    monkeypatch.setattr(alerts, "send_telegram", lambda t: sent.append(t) or True)
    assert alerts.notify(lv, f) == 1 and alerts.notify(lv, f) == 0
    assert alerts.notify({**lv, "date": "2026-12-23"}, f) == 1 and len(sent) == 2


def test_telegram_errors_do_not_log_the_token(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "SECRET123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")

    def boom(url, **kw):
        raise alerts.requests.ConnectionError(url)

    monkeypatch.setattr(alerts.requests, "post", boom)
    assert alerts.send_telegram("x") is False
    assert "SECRET123" not in caplog.text and "ConnectionError" in caplog.text
