"""Futures simulator: fills, rollover, charges, sizing, the account, and the locked test."""

import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from backend.backtest import fno_report as fr
from backend.backtest.futures import (
    Skip,
    portfolio,
    rates_on,
    run_profile,
    sessions_left,
    settle,
    walk,
)
from backend.core.config import AppConfig, FuturesConfig, HoldingConfig
from backend.core.db import make_engine, upgrade_db
from backend.data.fno_frame import Contracts, FnoStock, build_stock, contracts_of
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore
from backend.strategies.s20_squeeze_oi import SqueezeOI

SWING = HoldingConfig(name="Swing", max_days=10, target_r=2.0)
C = FuturesConfig()
ATR = 2.0  # first stop is 3 from the entry


def stock(bars, expiry_after=40, next_bars=None, lot=100.0, start="2024-10-01", ema=None,
          atr=ATR, events=()) -> FnoStock:
    """bars: (open, high, low, close) of the near contract. Bar 0 is the signal day."""
    idx = pd.bdate_range(start, periods=len(bars))
    a = np.array(bars, dtype=float)
    f = pd.DataFrame(a, columns=["open", "high", "low", "close"], index=idx)
    f["atr14"], f["ema20"], f["banned"], f["turnover_cr"] = atr, ema or 0.0, False, 100.0
    cols = [a] if next_bars is None else [a, np.array(next_bars, dtype=float)]
    exp = [idx[0] + pd.offsets.BDay(expiry_after + 21 * k) for k in range(len(cols))]
    n = len(idx)
    return FnoStock("X", f, Contracts(
        expiry=np.array([[np.datetime64(e, "ns") if e >= d else np.datetime64("NaT", "ns")
                          for e in exp] for d in idx]),
        **{k: np.column_stack([c[:, i] for c in cols])
           for i, k in enumerate(("open", "high", "low", "close"))},
        contracts=np.full((n, len(cols)), 50.0), lot=np.full((n, len(cols)), lot)),
        [pd.Timestamp(e) for e in events])


CAL = pd.bdate_range("2016-01-01", "2027-01-01").to_numpy()
FLAT = (100, 101, 99, 100)


def go(bars, side=1, h=SWING, c=C, **k):
    return walk(stock([FLAT, *bars], **k), 0, side, h, c, CAL)


# ------------------------------------------------------------------ fills
def test_entry_is_the_next_open_never_the_signal_day():
    p = go([(102, 102.5, 101, 102)] * 12)
    assert (p.entry_i, p.entry, p.risk) == (1, 102, 3)


@pytest.mark.parametrize("side,bars,exit_,why", [
    (1, [FLAT, (99, 99.5, 96.5, 97)], 97, "stop"),
    (-1, [FLAT, (101, 103.5, 100, 102)], 103, "stop"),
    (1, [FLAT, (95, 98, 94, 97)], 95, "stop"),  # gapped through: the open, not the stop
    (-1, [FLAT, (105, 106, 102, 104)], 105, "stop"),
    (1, [FLAT, (102, 106.5, 101, 105)], 106, "target"),
    (-1, [FLAT, (98, 99, 93, 95)], 94, "target"),
    (1, [FLAT, (108, 109, 107, 108)], 108, "target"),  # gapped past the target
    (1, [FLAT, (100, 107, 96, 105)], 97, "stop"),  # both touched: the stop came first
    (-1, [FLAT, (100, 104, 93, 95)], 103, "stop"),
    (1, [(100, 101, 96, 98)], 97, "stop"),  # on the entry day itself
])
def test_exits(side, bars, exit_, why):
    p = go(bars, side)
    assert (p.exit, p.reason) == (exit_, why)


def test_time_limit_counts_the_entry_day():
    p = go([(100, 101, 99, 100 + i / 10) for i in range(1, 15)])
    assert p.reason == "time limit" and p.exit_i == 10 and p.exit == 101.0
    p = go([(100, 101, 99, 100)] * 9, h=HoldingConfig(name="s", max_days=5, target_r=2))
    assert p.exit_i - p.entry_i + 1 == 5


def test_unfinished_trades_are_left_out():
    with pytest.raises(Skip, match="still open"):
        go([FLAT] * 4)


def test_atr_trail_only_moves_in_favour_and_counts_from_the_next_day():
    h = HoldingConfig(name="t", max_days=30, trail="atr")
    # closes 100, 108, 104: best 108, trail 108 - 3x2 = 102
    bars = [FLAT, (101, 109, 100.5, 108), (107, 107, 103, 104), (103, 103.5, 101, 101.5)]
    p = go(bars, h=h)
    assert (p.exit, p.reason, p.exit_i) == (102, "trailing stop", 4)
    q = go([(200 - o, 200 - lo, 200 - hi, 200 - c) for o, hi, lo, c in bars], -1, h=h)
    assert (q.exit, q.reason) == (98, "trailing stop")


def test_ema_trail_is_moved_to_the_futures_price_level():
    h = HoldingConfig(name="t", max_days=30, trail="ema20")
    s = stock([FLAT, FLAT, (103, 106, 102.5, 105), (104, 104.5, 102, 103)],
              ema=[95.0, 95.0, 102.0, 102.0])
    s.f["close"] = [99.0, 99.0, 104.0, 102.0]  # the share trades 1 below the future
    p = walk(s, 0, 1, h, C, CAL)
    assert (p.exit, p.reason) == (103, "trailing stop")  # 102 + 1


# ------------------------------------------------------------------ rollover
def roll_case(side=1, **k):
    near = [FLAT] * 8
    nxt = [(105, 106, 104, 105)] * 8  # next month trades 5 higher
    nxt[7] = (105, 112, 101, 111)
    return walk(stock(near, expiry_after=7, next_bars=nxt, **k), 0, side, SWING, C, CAL)


def test_rollover_moves_the_stop_and_target_and_books_no_false_profit():
    p = roll_case()
    # expiry is day 7, so the change comes at the close of day 5
    assert p.rolls == 1 and p.legs[0] == (1, 100, 5, 100) and p.legs[1][:2] == (5, 105)
    # stop 97 -> 102: hit on day 7, before the target 106 -> 111
    assert (p.exit, p.reason) == (102, "stop")
    m = settle(p, 100, 1, pd.bdate_range("2024-10-01", periods=8), 0)
    assert m.gross == pytest.approx(-300)  # the 5-point gap is not a gain
    assert p.marks[4:6] == [0, 0]


def test_new_trades_skip_a_contract_about_to_expire():
    s = stock([FLAT] * 4 + [(100, 101, 99, 100)] * 10, expiry_after=3,
              next_bars=[(105, 106, 104, 105)] * 14)
    p = walk(s, 0, 1, SWING, C, CAL)  # two sessions left on the entry day
    assert p.entry == 105 and p.rolls == 0


def test_without_a_next_contract_it_closes_on_expiry_day():
    p = walk(stock([FLAT] * 8, expiry_after=6), 0, 1, SWING, C, CAL)
    assert (p.reason, p.exit_i) == ("expiry", 6)


def test_sessions_left_knows_holidays_and_works_past_the_calendar():
    cal = np.array(["2024-10-28", "2024-10-29", "2024-10-31"], dtype="datetime64[ns]")
    d = np.datetime64
    assert sessions_left(cal[0], d("2024-10-31", "ns"), cal) == 2  # the 30th was a holiday
    assert sessions_left(cal[2], d("2024-11-05", "ns"), cal) == 3


# ------------------------------------------------------------------ money
def test_charges_for_one_order():
    r = rates_on(dt.date(2024, 10, 17))
    grows, flat = r.order(1_000_000, sell=True)
    # STT 200; exchange 18.30 + SEBI 1, both plus 18% GST; brokerage 20 plus GST
    assert grows == pytest.approx(200 + 19.30 * 1.18)
    assert flat == pytest.approx(23.6)
    assert r.order(1_000_000, sell=False)[0] == pytest.approx(20 + 19.30 * 1.18)


@pytest.mark.parametrize("day,stt", [(dt.date(2023, 3, 31), 0.01), (dt.date(2023, 4, 1), 0.0125),
                                     (dt.date(2024, 9, 30), 0.0125), (dt.date(2024, 10, 1), 0.02),
                                     (dt.date(2026, 3, 31), 0.02), (dt.date(2026, 4, 1), 0.05)])
def test_stt_changes_on_the_right_day(day, stt):
    assert rates_on(day).stt_sell == stt


def test_one_real_trade_by_hand():
    """ZYDUSLIFE, sold short at the open of 17 Oct 2024 after a signal on the 16th. NSE's
    futures prices; ATR(14) was 25.8838. Worked out on paper from these numbers:

      stop 1020 + 38.8257 = 1058.83, target 1020 - 77.65 = 942.35; neither was touched
      October expires on the 31st, so on the 29th: buy back at 1004.05, sell November at 1010.10
      day 10 is the 30th: buy back at 990.60
      gross     (1020 - 1004.05) + (1010.10 - 990.60) = 35.45 x 900             = 31,905.00
      slippage  0.05% of 900 x (1020 + 1004.05 + 1010.10 + 990.60)              =  1,811.14
      STT       0.02% of 900 x (1020 + 1010.10)                                 =    365.42
      stamp     0.002% of 900 x (1004.05 + 990.60)                              =     35.90
      exchange + SEBI 0.00193% of 3,622,275 = 69.91; brokerage 80; GST 26.98    =    176.89
      net       31,905.00 - 1,811.14 - 578.21                                   = 29,515.65
      R         29,515.65 / (38.8257 x 900)                                     =     0.845
    """
    oct_ = [(1055.55, 1055.55, 1010.1, 1021.9), (1020, 1029.7, 1013.75, 1024.95),
            (1024.6, 1034, 1016.3, 1026.9), (1028.55, 1030, 1004.6, 1006.9),
            (1016.65, 1016.65, 984.95, 988.5), (991.9, 1016.55, 985.4, 1001),
            (1005.85, 1010.15, 997.5, 1006.75), (1004.55, 1010.95, 986.15, 991.3),
            (982.95, 1018.5, 976.95, 1007.55), (1009.55, 1012.1, 987.25, 1004.05),
            (1001.15, 1009.9, 983, 984.85)]
    nov = [(1062, 1062, 1017, 1029.15), (1029.15, 1035.55, 1020.2, 1030.7),
           (1031.05, 1039.9, 1023.2, 1033.15), (1033.05, 1036.75, 1011.8, 1013.7),
           (1014.8, 1017.6, 991.25, 995.5), (1000.95, 1023.15, 992, 1007.3),
           (1000, 1015.8, 1000, 1013.35), (1014, 1017, 993, 997.55),
           (1008.45, 1024.15, 983.15, 1013.9), (1023.3, 1023.3, 993.35, 1010.1),
           (1009.3, 1014.4, 988.95, 990.6)]
    s = stock(oct_, expiry_after=11, next_bars=nov, lot=900, start="2024-10-16", atr=25.8838)
    assert s.f.index[-1] == pd.Timestamp("2024-10-30")
    regime = pd.Series(["bull"], index=[pd.Timestamp("2024-01-01")])
    sig = {"X": pd.Series([-1] + [0] * 10, index=s.f.index)}
    t, _, _ = run_profile({"X": s}, sig, SWING, C, 5_000_000, CAL, regime)
    x = t.iloc[0]
    assert (x.lots, x.rolls, x.exit_reason, x.hold_days) == (1, 1, "time limit", 10)
    assert x.gross == pytest.approx(31905.00, abs=0.01)
    assert x.slippage == pytest.approx(1811.14, abs=0.01)
    assert x.charges == pytest.approx(365.42 + 35.90 + 176.89, abs=0.02)
    assert x.net == pytest.approx(29515.65, abs=0.03)
    assert x.r == pytest.approx(0.8447, abs=0.0001)


# ------------------------------------------------------------------ all trades
REG = pd.Series(["bull"], index=[pd.Timestamp("2020-01-01")])


def profile(s, days, side=1, c=C, capital=5_000_000):
    g = pd.Series(0, index=s.f.index)
    g.iloc[days] = side
    return run_profile({"X": s}, {"X": g}, SWING, c, capital, CAL, REG)


def test_lots_are_rounded_down_and_too_big_ones_are_skipped_and_counted():
    s = stock([FLAT] * 14, lot=6000)  # one lot risks 18,000
    t, _, _ = profile(s, [0])
    assert t.lots.iloc[0] == 2  # 50,000 / 18,000
    t, _, skipped = profile(s, [0], capital=1_000_000)
    assert t.empty and list(skipped.reason) == ["one lot risks more than the limit"]


def test_one_trade_per_stock_at_a_time():
    t, _, skipped = profile(stock([FLAT] * 26), [0, 5, 10])
    assert len(t) == 2 and list(skipped.reason) == ["already in this stock"]


def test_banned_on_the_entry_day():
    s = stock([FLAT] * 14)
    s.f.loc[s.f.index[1], "banned"] = True
    assert list(profile(s, [0])[2].reason) == ["in the F&O ban period"]
    assert len(profile(s, [0], c=FuturesConfig(exclude_banned=False))[0]) == 1


def test_trades_across_a_demerger_are_dropped():
    s = stock([FLAT] * 14, events=["2024-10-04"])
    assert list(profile(s, [0])[2].reason) == ["demerger or rights issue during the trade"]


def test_account_values_open_trades_daily_and_limits_exposure():
    days = pd.bdate_range("2024-01-01", periods=5)
    base = {"side": 1, "signal_date": days[0], "entry_date": days[1], "exit_date": days[3],
            "entry": 100.0, "risk": 10.0, "lot": 100.0, "lots": 10, "net": 5000.0}
    t = pd.DataFrame([{**base, "id": "A", "symbol": "A", "turnover_cr": 50.0},
                      {**base, "id": "B", "symbol": "B", "turnover_cr": 90.0}])
    marks = {"A": [0, -20, 5], "B": [0, -20, 5]}
    sd = {"A": days, "B": days}
    p = portfolio(t, marks, days, sd, C, 1_000_000)
    # 10 lots each = 1,000 shares; both 20 down on day 2: 40,000 of 1,000,000
    assert p["taken"] == 2 and p["max_drawdown_pct"] == -4.0
    assert p["final_equity"] == 1_010_000
    # 1.5x the account in contracts: B is traded more, so it goes first; A gets what is left
    p = portfolio(t.assign(entry=1000.0), marks, days, sd, FuturesConfig(max_exposure_x=1.5),
                  1_000_000)
    assert p["final_equity"] == 1_000_000 + 5000 + 2500
    p = portfolio(t, marks, days, sd, FuturesConfig(max_open_positions=1), 1_000_000)
    assert (p["taken"], p["not_taken"]) == (1, 1)


# ------------------------------------------------------------------ frames from the database
@pytest.fixture
def db():
    eng = make_engine("sqlite:///:memory:")
    upgrade_db(eng)
    return PriceStore(eng), FnoStore(eng)


def fill(fs: FnoStore, n=60, split_at=40, expiry=lambda d: dt.date(2024, 6, 27)):
    """A stock at 200 that splits 2 for 1, with futures 1% above the share."""
    days = [d.date() for d in pd.bdate_range("2024-01-01", periods=n)]
    for i, d in enumerate(days):
        f = 1 if i < split_at else 2
        px = (200 + i % 5) / f
        fs.save_cash(d, pd.DataFrame([{
            "symbol": "ABC", "open": px, "high": px * 1.01, "low": px * 0.99, "close": px,
            "prev_close": px, "volume": 1000 * f, "turnover": 2e8}]))
        fs.save_futures(d, pd.DataFrame([{
            "symbol": "ABC", "expiry": pd.Timestamp(expiry(d)), "open": px * 1.01,
            "high": px * 1.02, "low": px, "close": px * 1.01, "settle": px, "contracts": 10,
            "value": 1.0, "oi": 50_000 * f, "lot": 250 * f}]))
        fs.log_file("fo", d, "ok", 1)
    fs.save_actions(pd.DataFrame([{"symbol": "ABC", "ex_date": days[split_at],
                                   "purpose": "SPLIT", "kind": "split", "factor": 2.0}]))
    return days


def test_a_split_changes_nothing_that_matters(db):
    _, fs = db
    days = fill(fs)
    s = build_stock(fs, "ABC", AppConfig())
    i = s.f.index.get_loc(pd.Timestamp(days[39]))
    assert s.fut.close[i, 0] / s.fut.close[i + 1, 0] == pytest.approx(204 / 200)
    assert set(s.fut.lot[:, 0]) == {500.0}  # today's shares, before and after
    assert s.f["oi_chg_pct"].iloc[1:].abs().max() < 1e-9
    raw = fs.futures("ABC").iloc[39]
    assert s.fut.close[39, 0] * s.fut.lot[39, 0] == pytest.approx(raw["close"] * raw["lot"])


def test_nothing_after_the_cut_off_reaches_the_frame(db):
    """Same rows up to day T whether or not later days exist, a later split included. (Prices
    are on today's share basis, so they are compared after removing that scale.)"""
    _, fs = db
    days = fill(fs)
    full = build_stock(fs, "ABC", AppConfig())
    cut = build_stock(fs, "ABC", AppConfig(), end=pd.Timestamp(days[35]))
    assert cut.f.index[-1] == pd.Timestamp(days[35]) and len(cut.fut.close) == 36
    cols = ["vol_x", "oi_chg_pct", "member", "turnover_cr"]
    pd.testing.assert_frame_equal(cut.f[cols], full.f[cols].iloc[:36])
    np.testing.assert_allclose(cut.f.close.pct_change().iloc[1:],
                               full.f.close.pct_change().iloc[1:36])


def test_moving_an_expiry_date_is_not_new_open_interest(db):
    """June 2023: NSE moved the expiry from the 29th to the 28th while it was trading."""
    _, fs = db
    move = dt.date(2024, 2, 1)
    fill(fs, split_at=59, expiry=lambda d: dt.date(2024, 6, 27 if d < move else 26))
    oi = fs.open_interest("ABC")
    assert oi["oi_chg_pct"].iloc[1:58].abs().max() < 1e-9
    assert build_stock(fs, "ABC", AppConfig()).fut.close.shape[1] == 1  # still one contract


def test_untraded_contracts_have_no_fill_price():
    idx = pd.DatetimeIndex(["2024-01-01"])
    raw = pd.DataFrame([{"date": idx[0], "expiry": pd.Timestamp("2024-01-25"), "open": 0.0,
                         "high": 0.0, "low": 0.0, "close": 100.0, "contracts": 0, "lot": 50}])
    k = contracts_of(raw, idx, np.ones(1))
    assert np.isnan(k.open[0, 0]) and k.close[0, 0] == 100


def test_ban_list_of_the_entry_day(db):
    _, fs = db
    a, b = dt.date(2024, 1, 4), dt.date(2024, 1, 5)
    fs.save_ban(a, ["OLD"])
    fs.log_file("ban", a, "ok", 1)
    assert fs.ban_for_entry_after(a) == (a, ["OLD"])  # the next list is not out yet
    fs.log_file("ban", b, "ok", 0)
    assert fs.ban_for_entry_after(a) == (b, [])  # out, and empty


# ------------------------------------------------------------------ the locked test
def test_report_refuses_data_from_the_final_test():
    s = stock([FLAT] * 14, start="2024-12-20")
    with pytest.raises(ValueError, match="locked"):
        fr.build(SqueezeOI(), AppConfig(), {"X": s}, CAL, pd.Series(dtype=float))


def test_saved_reports_never_contain_the_final_test():
    cfg = AppConfig()
    cfg.fno.futures = FuturesConfig()
    t = fr.load_trades(cfg, "squeeze_oi")
    assert len(t) > 500 and t.exit_date.max() <= "2024-12-31"
    rep = fr.load_report(cfg, "squeeze_oi")
    assert rep["validation_end"] == "2024-12-31"
    years = {y for p in rep["profiles"].values() for s in p["sides"].values()
             for y in s["by_year"]}
    assert max(years) == "2024"


def test_saved_report_belongs_to_the_current_settings():
    """Change a rule, a charge or config.yaml: run python -m backend.backtest.fno_report."""
    from backend.core.config import load_config

    cfg = load_config()
    for s in fr.futures_strategies(cfg):
        assert fr.load_report(cfg, s.key)["cache_key"] == fr.settings_key(s, cfg), s.key


def test_incomplete_history_keeps_the_old_report_and_says_so(db, tmp_path, monkeypatch):
    store, _ = db
    cfg = AppConfig()
    monkeypatch.setattr(fr, "report_dir", lambda cfg: tmp_path)
    strat = SqueezeOI()
    assert fr.run_all(store, cfg, [strat]) == {}
    d = fr.report_dir(cfg)
    (d / "squeeze_oi.json").write_text(json.dumps({"strategy": "squeeze_oi", "cache_key": "x"}))
    assert fr.run_all(store, cfg, [strat])["squeeze_oi"]["outdated"] is True


def test_settings_are_counted_once_each(tmp_path, monkeypatch):
    cfg = AppConfig()
    monkeypatch.setattr(fr, "report_dir", lambda cfg: tmp_path)
    rep = {"profiles": {"swing": {"sides": {"all": {"tuning": {"trades": 0}}}}}}
    for p in ({}, {}, {"squeeze_pct": 10}, {"squeeze_pct": 10.0}, {"min_volume_x": 3.0}):
        fr.log_settings(SqueezeOI(p), cfg, rep)
    assert fr.tried(cfg, "squeeze_oi") == 2


def test_range_is_wide_for_few_clustered_trades():
    t = pd.DataFrame({"signal_date": pd.date_range("2020-01-01", periods=240, freq="3D"),
                      "r": np.tile([1.0, -1.0], 120)})
    lo, hi = fr.mean_ci(t)
    assert lo < 0 < hi and hi - lo < 0.4
    assert fr.mean_ci(t.head(10)) is None
