"""Share strategies with and without open interest and delivery filters."""

import json

import numpy as np
import pandas as pd
import pytest

from backend.backtest import confirm as c
from backend.backtest.data import BacktestData
from backend.backtest.engine import SimConfig
from backend.backtest.report import run_trades
from backend.core.config import AppConfig
from backend.data.fno_frame import FnoStock
from backend.fno_scan import tag_signals
from backend.strategies.common import frame
from backend.strategies.registry import load_strategies
from tests.strategies.test_squeeze_oi import EMPTY

CFG = AppConfig()


def rows(*days, sym="A", **kw):
    """(signal day, exit day, r) in January 2020."""
    d = {"strategy": "s", "symbol": sym, "exit_reason": "stop", "ret_pct": 1.0,
         "tag": "long_buildup", "deliv_x": 1.5, **kw}
    return pd.DataFrame([{**d, "signal_date": f"2020-01-{a:02}", "exit_date": f"2020-01-{b:02}",
                          "r": r, "win": r > 0} for a, b, r in days])


def test_one_open_trade_per_stock():
    t = pd.concat([rows((1, 5, 1), (3, 4, 2), (5, 7, 3), (6, 9, 4)), rows((2, 8, 5), sym="B")])
    # the 3rd is still open days, the 5th is the exit day itself: both are missed
    assert c.one_at_a_time(t)["r"].tolist() == [1, 4, 5]


def test_a_filtered_signal_frees_the_stock_for_the_next_one():
    t = rows((1, 5, 1), (3, 4, 2))
    t.loc[0, "tag"] = "short_buildup"
    kept = c.one_at_a_time(t[c.keep(t, "long_buildup", CFG)])
    assert kept["r"].tolist() == [2]


def test_a_trade_through_a_demerger_blocks_but_is_not_counted():
    t = rows((1, 5, 1), (3, 4, 2), (6, 8, 3))
    t.loc[0, "exit_reason"] = "jump"
    assert c.one_at_a_time(t)["r"].tolist() == [3]


@pytest.mark.parametrize("key,want", [
    ("none", [1, 1, 1, 1]), ("long_buildup", [1, 0, 0, 1]), ("no_short_buildup", [1, 0, 1, 1]),
    ("delivery", [1, 1, 0, 0]), ("both", [1, 0, 0, 0])])
def test_filters(key, want):
    t = pd.DataFrame({"tag": ["long_buildup", "short_buildup", "neutral", "long_buildup"],
                      "deliv_x": [1.01, 3.0, 0.9, 1.0]})
    assert c.keep(t, key, CFG).astype(int).tolist() == want


def many(n_months, base, kept_r, kept_every=2):
    """Same signals every month; the kept half earns `kept_r`, the rest `base`."""
    out = []
    for m in pd.period_range("2020-01", periods=n_months, freq="M"):
        for i in range(12):
            good = i % kept_every == 0
            r = (kept_r if good else base) + (0.1 if i % 4 < 2 else -0.1)
            out.append({"strategy": "s", "symbol": f"S{i}", "signal_date": f"{m}-02",
                        "exit_date": f"{m}-09", "exit_reason": "stop", "r": r, "ret_pct": r,
                        "win": r > 0, "tag": "long_buildup" if good else "neutral",
                        "deliv_x": 0.5})
    return pd.DataFrame(out)


@pytest.mark.parametrize("base,kept,want", [(0, 1, "helped"), (0, -1, "hurt"),
                                            (0.2, 0.2, "unclear")])
def test_verdicts(base, kept, want):
    x = c.compare(many(60, base, kept), CFG)  # 2020-2024: both periods
    f = x["filters"]["long_buildup"]
    assert f["verdict"] == want and f["kept_pct"] == 50
    assert f["diff"]["both"] == pytest.approx((kept - base) / 2, abs=1e-3)
    assert f["diff"]["ci"][0] <= f["diff"]["both"] <= f["diff"]["ci"][1]
    assert x["filters"]["delivery"]["verdict"] == "few"  # nothing kept
    json.dumps(x, allow_nan=False)


def test_a_gain_in_one_period_only_is_not_called_help():
    t = many(60, 0, 1)
    late = t["signal_date"] > "2023"
    t.loc[late & (t["tag"] == "long_buildup"), "r"] -= 1.5
    assert c.compare(t, CFG)["filters"]["long_buildup"]["verdict"] == "unclear"


# ------------------------------------------------------------------ real strategies
def stock(sym, seed, n=700):
    rng = np.random.default_rng(seed)
    px = 200 * np.exp(np.cumsum(rng.normal(0.0008, 0.015, n)))
    f = pd.DataFrame({"open": px * (1 + rng.normal(0, 0.004, n)), "close": px,
                      "volume": rng.uniform(4e6, 9e6, n)},
                     index=pd.bdate_range("2019-01-01", periods=n))
    f["high"] = f[["open", "close"]].max(axis=1) * (1 + rng.uniform(0, 0.01, n))
    f["low"] = f[["open", "close"]].min(axis=1) * (1 - rng.uniform(0, 0.01, n))
    f = frame(f)
    f["member"], f["oi_chg_pct"] = True, rng.normal(0, 3, n)
    f["deliv_x"] = rng.uniform(0.4, 2, n)
    return FnoStock(sym, f, EMPTY, [])


@pytest.fixture(scope="module")
def sample():
    stocks = {s: stock(s, i) for i, s in enumerate("ABCD")}
    nifty = stock("N", 99).f["close"]
    info = pd.DataFrame({"universes": ["nifty50"] * 4, "industry": ["x"] * 4},
                        index=list("ABCD"))
    return stocks, nifty, info


def test_without_a_filter_it_is_the_normal_backtest(sample):
    d = c.share_data(sample[0], sample[1], {}, sample[2], CFG)
    seen = 0
    for s in load_strategies(CFG.strategies, "cash"):
        a = run_trades(d, s, SimConfig())
        b = c.one_at_a_time(c.signal_trades(d, s, SimConfig(overlap=True)))
        cols = ["symbol", "signal_date", "exit_date", "r"]
        pd.testing.assert_frame_equal(a[cols], b[cols].reset_index(drop=True))
        seen += len(a)
    assert seen > 100


def test_days_outside_fno_or_without_figures_are_never_used(sample):
    stocks = {k: FnoStock(k, s.f.copy(), EMPTY, []) for k, s in sample[0].items()}
    f = stocks["A"].f
    f.loc[f.index[:400], "member"] = False
    f.iloc[450:500, f.columns.get_loc("deliv_x")] = np.nan
    f.iloc[550:600, f.columns.get_loc("oi_chg_pct")] = np.nan
    ok = c.share_data(stocks, sample[1], {}, sample[2], CFG).frames["A"]["filter_ok"]
    assert not ok.iloc[:400].any() and not ok.iloc[450:500].any() and not ok.iloc[550:600].any()
    assert ok.iloc[400:450].all() and ok.iloc[500:550].all()


def test_tags_do_not_use_later_days(sample):
    full = c.share_data(sample[0], sample[1], {}, sample[2], CFG)
    cut = {k: FnoStock(k, s.f.iloc[:500], EMPTY, []) for k, s in sample[0].items()}
    part = c.share_data(cut, sample[1].iloc[:500], {}, sample[2], CFG)
    for k in cut:
        for col in ("tag", "filter_ok"):
            pd.testing.assert_series_equal(part.frames[k][col], full.frames[k][col].iloc[:500])
    pd.testing.assert_frame_equal(part.rs6, full.rs6.iloc[:500], check_freq=False)


def test_the_test_data_stops_at_the_lock(monkeypatch):
    """run() takes its stocks from fno_report.test_data, which cuts at validation_end."""
    from backend.backtest import fno_report

    assert c.test_data is fno_report.test_data
    ends = {}
    monkeypatch.setattr(fno_report, "load_stocks",
                        lambda e, cfg, end=None: ends.setdefault("end", end) and {})

    class Store:
        engine = None

        def load(self, sym, end=None):
            ends["nifty"] = end
            return pd.DataFrame({"close": []})

    monkeypatch.setattr(fno_report, "FnoStore",
                        lambda e: type("F", (), {"sessions": lambda s: pd.Series([1])})())
    fno_report.test_data(Store(), CFG)
    assert ends["end"].date() == ends["nifty"] == CFG.fno.futures.validation_end


# ------------------------------------------------------------------ saved report
def test_report_belongs_to_the_current_rules():
    from backend.core.config import load_config

    cfg = load_config()
    saved = c.load_saved(cfg)
    strats = load_strategies(cfg.strategies, "cash")
    assert set(saved["strategies"]) == {s.key for s in strats}
    for s in strats:
        assert saved["strategies"][s.key]["cache_key"] == c.strategy_key(s, cfg), (
            f"{s.key}: run python -m backend.backtest.confirm")
    assert saved["validation_end"] == "2024-12-31"


def test_int_and_float_settings_are_the_same_key():
    s = load_strategies(CFG.strategies, "cash")[0]
    before = c.strategy_key(s, CFG)
    s.params = {k: float(v) if type(v) is int else v for k, v in s.params.items()}
    assert c.strategy_key(s, CFG) == before


# ------------------------------------------------------------------ on today's signals
def test_signals_are_tagged_only_with_their_own_day():
    line = {"symbol": "A", "tag": "short_covering", "oi_chg_pct": -4.0, "deliv_x": 1.3}
    sig = [{"ticker": "A", "date": "2026-12-28"}, {"ticker": "A", "date": "2026-12-29"},
           {"ticker": "Z", "date": "2026-12-28"}]
    tag_signals(sig, "2026-12-28", [line])
    assert sig[0]["oi_tag"] == "short_covering" and sig[0]["deliv_x"] == 1.3
    assert sig[1]["oi_known"] is False and sig[1]["oi_tag"] is None
    assert sig[2]["oi_known"] is None and sig[2]["deliv_x"] is None


def test_share_data_keeps_the_pool_out_of_the_test(sample):
    stocks, nifty, info = sample
    pool = {"P": stock("P", 50).f}
    d = c.share_data(stocks, nifty, pool, info, CFG)
    assert isinstance(d, BacktestData) and "P" not in d.frames and "P" in d.rs6
