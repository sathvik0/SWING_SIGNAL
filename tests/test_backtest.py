"""Backtest engine: fill rules, exits, costs, candidates superset, no lookahead, portfolio."""

import math

import numpy as np
import pandas as pd
import pytest

from backend.backtest.data import market_bull
from backend.backtest.engine import SimConfig, run_symbol, simulate
from backend.backtest.metrics import portfolio_sim, trade_stats
from backend.strategies.base import (
    MEAN_REVERSION_EXIT,
    TREND_EXIT,
    ExitPlan,
    ScanContext,
    SeriesContext,
    Signal,
)
from backend.strategies.common import frame
from backend.strategies.registry import strategy_classes
from tests.fixtures.synthetic import bdays
from tests.strategies.test_strategies import rough_walk

NOCOST = SimConfig(round_trip_cost_pct=0.0, slippage_bps=0.0)


def bars(rows):
    """rows of (open, high, low, close)."""
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=bdays(len(rows)))
    df["volume"] = 1e6
    df["ema20"] = df["close"]  # trail tests override
    return df


def sig(entry=100.0, stop=95.0, t1=110.0, t2=115.0, etype="stop", cat="trend"):
    return Signal(ticker="X", date=bdays(1)[0].date(), strategy="t", category=cat,
                  entry_trigger=entry, stop=stop, target1=t1, target2=t2, exit_rule="",
                  rationale="", entry_type=etype)


class Dummy:
    def trail_stop(self, f, stop, entry):
        return None


def run(df, s, plan=TREND_EXIT, exit_sig=None, cfg=NOCOST, i=0):
    return simulate(df, i, s, plan, Dummy(), exit_sig, cfg)


def test_stop_entry_fills_at_trigger_or_gap_open_or_lapses():
    base = [(99, 99.5, 98, 99)]
    j, t = run(bars(base + [(99, 101, 98.5, 100.5), (100.5, 100.6, 100.2, 100.4)]), sig())
    assert t["entry"] == 100.0  # trigger touched intraday
    _, t = run(bars(base + [(102, 103, 101, 102.5), (102, 102.2, 101.8, 102)]), sig())
    assert t["entry"] == 102.0  # gapped above: filled at the open
    assert run(bars(base + [(99, 99.9, 98.5, 99.5)]), sig()) is None  # never reached


def test_stop_hit_and_gap_through_stop():
    df = bars([(99, 99.5, 98, 99), (99, 101, 99, 100), (99, 99.5, 94, 95)])
    _, t = run(df, sig())
    assert t["exit_reason"] == "stop" and math.isclose(t["exit"], 95.0)
    assert math.isclose(t["r"], -1.0)
    df = bars([(99, 99.5, 98, 99), (99, 101, 99, 100), (90, 91, 89, 90)])
    _, t = run(df, sig())
    assert math.isclose(t["exit"], 90.0) and t["r"] < -1.9  # gap through: filled at open


def test_buy_stop_entry_day_checks_only_the_stop():
    # entry day reaches T1 as well: conservative, no target on the entry bar
    df = bars([(99, 99.5, 98, 99), (99, 111, 99, 108), (108, 109, 107, 108)])
    _, t = run(df, sig())
    assert not t["hit_t1"]


def test_partial_at_t1_then_t2():
    df = bars([(99, 99.5, 98, 99), (99, 101, 99, 100), (101, 111, 100, 110),
               (110, 116, 109, 115)])
    j, t = run(df, sig())
    assert t["hit_t1"] and t["exit_reason"] == "target2" and j == 3
    assert math.isclose(t["exit"], (110 + 115) / 2)
    assert math.isclose(t["r"], 2.5)


def test_ema20_trail_after_t1_exits_next_open():
    df = bars([(99, 99.5, 98, 99), (99, 101, 99, 100), (101, 111, 100, 110),
               (110, 111, 104, 105), (104, 104.5, 103, 104)])
    df["ema20"] = [99, 99, 106, 106, 106]
    j, t = run(df, sig())
    assert t["exit_reason"] == "trail_ema20" and j == 4
    assert math.isclose(t["exit"], (110 + 104) / 2)


def test_open_entry_rule_exit_and_time_stop():
    df = bars([(99, 99.5, 98, 99), (98, 99, 97, 98.5), (98.5, 100, 98, 99.8),
               (100.5, 101, 100, 100.8)])
    ex = np.array([False, False, True, False])
    s = sig(entry=99, stop=90, t1=None, t2=None, etype="open", cat="mean_reversion")
    j, t = run(df, s, MEAN_REVERSION_EXIT, ex)
    assert t["entry"] == 98.0 and t["exit_reason"] == "rule" and j == 3
    assert math.isclose(t["exit"], 100.5)
    plan = ExitPlan(kind="rule", target1_r=None, target2_r=None, partial_pct=0, trail=None,
                    time_stop_days=2)
    j, t = run(df, s, plan, np.zeros(4, bool))
    assert t["exit_reason"] == "time" and j == 2 and math.isclose(t["exit"], 99.8)


def test_close_entry_and_limit_target():
    df = bars([(97, 99, 96.5, 98.5), (98.6, 100.5, 98, 100), (100, 101, 99, 100)])
    s = sig(entry=98.5, stop=90, t1=100.2, t2=None, etype="close", cat="mean_reversion")
    plan = ExitPlan(kind="gap_fill", target1_r=None, target2_r=None, partial_pct=0, trail=None,
                    time_stop_days=10, limit_target=True)
    j, t = run(df, s, plan)
    assert t["entry"] == 98.5 and t["exit_reason"] == "target" and j == 1
    assert math.isclose(t["exit"], 100.2) and t["hold_days"] == 1


def test_costs_and_slippage_reduce_return():
    df = bars([(99, 99.5, 98, 99), (99, 101, 99, 100), (101, 111, 100, 110),
               (110, 116, 109, 115)])
    _, free = run(df, sig())
    _, paid = run(df, sig(), cfg=SimConfig(round_trip_cost_pct=0.2, slippage_bps=5))
    assert paid["ret_pct"] < free["ret_pct"] - 0.2
    assert paid["entry"] > 100.0


def test_without_stops_ignores_disaster_stop_for_mean_reversion():
    df = bars([(99, 99.5, 98, 99), (98, 99, 97, 98), (85, 86, 80, 84), (84, 99, 84, 98)])
    s = sig(entry=99, stop=90, t1=None, t2=None, etype="open", cat="mean_reversion")
    plan = ExitPlan(kind="rule", target1_r=None, target2_r=None, partial_pct=0, trail=None,
                    time_stop_days=3)
    _, with_stop = run(df, s, plan, np.zeros(4, bool))
    _, no_stop = run(df, s, plan, np.zeros(4, bool),
                     SimConfig(round_trip_cost_pct=0, slippage_bps=0, with_stops=False))
    assert with_stop["exit_reason"] == "stop" and no_stop["exit_reason"] == "time"


# --------------------------------------------------------------- strategies
def series_ctx(f, bench):
    idx = f.index
    return SeriesContext(symbol="X", market_bull=market_bull(bench).reindex(idx).fillna(False),
                         rs_rank_3m=pd.Series(90.0, index=idx),
                         rs_rank_6m=pd.Series(90.0, index=idx), universes=("nifty100",))


def bull_bench(n):
    return pd.Series(np.linspace(100, 200, n), index=bdays(n), name="close")


@pytest.mark.parametrize("key", sorted(strategy_classes()))
@pytest.mark.parametrize("seed", [3, 11])
def test_candidates_cover_every_scan_signal(key, seed):
    """candidates() may only pre-filter: it must be True wherever scan() fires."""
    strat = strategy_classes()[key]()
    df = rough_walk(n=520, seed=seed, drift=0.0012)
    bench = bull_bench(len(df))
    f = frame(df)
    cand = strat.candidates(f, series_ctx(f, bench))
    if cand is None:
        pytest.skip("no pre-filter")
    cand = cand.fillna(False).to_numpy(bool)
    missed = []
    for i in range(strat.min_bars, len(f)):
        ctx = ScanContext(symbol="X", bench_close=bench.iloc[: i + 1], universes=("nifty100",),
                          rs_rank_3m=90.0, rs_rank_6m=90.0)
        if strat.scan(f.iloc[: i + 1], ctx) is not None and not cand[i]:
            missed.append(f.index[i])
    assert not missed, f"{key}: candidates missed {missed[:3]}"


@pytest.mark.parametrize("key", ["trend_pullback", "double_sevens", "darvas_box", "rsi2_trend"])
def test_backtest_has_no_lookahead(key):
    """Trades that closed before a cutoff are identical with or without later data."""
    strat = strategy_classes()[key]()
    df = rough_walk(n=700, seed=5, drift=0.0012)
    bench = bull_bench(len(df))
    cfg = SimConfig()

    def trades(frame_df):
        f = frame(frame_df)
        f["filter_ok"] = True
        b = bench.loc[: f.index[-1]]
        return run_symbol("X", f, strat, series_ctx(f, b), b, None, (), cfg)

    full = trades(df)
    cut = df.index[550]
    part = trades(df.loc[:cut])
    done = lambda ts: [t.to_dict() for t in ts if pd.Timestamp(t.exit_date) < cut]  # noqa: E731
    assert done(part) == done(full)
    assert len(done(full)) > 0


# --------------------------------------------------------------- metrics
def trade_frame(rows):
    return pd.DataFrame(rows, columns=["symbol", "entry_date", "exit_date", "entry", "risk",
                                       "ret_pct", "r", "hold_days", "hit_t1", "rs6"])


def test_trade_stats():
    t = trade_frame([("A", "2020-01-01", "2020-01-05", 100, 5, 10.0, 2.0, 4, True, 50),
                     ("B", "2020-01-02", "2020-01-06", 100, 5, -5.0, -1.0, 4, False, 50),
                     ("C", "2020-01-03", "2020-01-07", 100, 5, -5.0, -1.0, 4, False, 50)])
    s = trade_stats(t, years=1)
    assert s["trades"] == 3 and s["win_rate"] == pytest.approx(33.3)
    assert s["profit_factor"] == 1.0 and s["expectancy_r"] == 0.0
    assert s["largest_loss_pct"] == -5.0


def test_portfolio_respects_max_concurrent_and_sizes_by_risk():
    rows = [(s, "2020-01-01", "2020-01-10", 100, 5, 10.0, 2.0, 7, True, r)
            for s, r in [("A", 90), ("B", 80), ("C", 70)]]
    t = trade_frame(rows)
    p = portfolio_sim(t, 100_000, 1.0, 20.0, 2, pd.Timestamp("2020-01-01"),
                      pd.Timestamp("2021-01-01"))
    assert p["taken"] == 2 and p["skipped"] == 1
    # 1% risk / ₹5 risk per share = 200 shares; 20% cap = 200 shares; +10% each
    assert p["final_equity"] == 100_000 + 2 * 200 * 100 * 0.10
