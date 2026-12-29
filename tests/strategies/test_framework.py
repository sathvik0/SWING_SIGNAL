"""Tests that apply to every registered strategy, plus sizing/filters/runner."""

import numpy as np
import pandas as pd
import pytest

from backend.core.config import AppConfig, FilterConfig, SizingConfig
from backend.sizing import size_position
from backend.strategies.base import ScanContext
from backend.strategies.filters import passes_global_filters, window_has_anomaly
from backend.strategies.registry import load_strategies, strategy_classes
from backend.strategies.runner import scan_universe
from tests.fixtures.synthetic import ohlcv_from_closes, random_walk
from tests.strategies.test_darvas_box import box_series


def test_registry_discovers_darvas():
    assert "darvas_box" in strategy_classes()


def test_load_strategies_overrides_and_disable():
    s = {x.key: x for x in load_strategies({"darvas_box": {"box_window": 40}})}
    assert s["darvas_box"].params["box_window"] == 40
    assert "darvas_box" not in {x.key for x in load_strategies({"darvas_box": {"enabled": False}})}


# The futures strategies need open interest: see test_squeeze_oi.py for the same check
@pytest.mark.parametrize("key", [k for k, c in strategy_classes().items() if c.market == "cash"])
def test_no_lookahead_and_sane_levels(key):
    """Signals on day t are identical whatever happens after t, and levels are sane."""
    strat = strategy_classes()[key]()
    base = random_walk(500, seed=3, drift=0.0012, vol=0.012)
    rng = np.random.default_rng(1)
    bench = pd.Series(np.linspace(100, 150, len(base)), index=base.index)
    for t in range(strat.min_bars, len(base) - 1, 3):
        future = base.iloc[t + 1 :].copy()
        future[["open", "high", "low", "close"]] *= rng.uniform(0.5, 1.5)
        alt = pd.concat([base.iloc[: t + 1], future])
        ctx = ScanContext("X", bench_close=bench.iloc[: t + 1], universes=("nifty100",),
                          rs_rank_3m=90, rs_rank_6m=90)
        s1 = strat.scan(base.iloc[: t + 1], ctx)
        s2 = strat.scan(alt.iloc[: t + 1], ctx)
        assert (s1 is None) == (s2 is None)
        if s1:
            assert s1.to_dict() == s2.to_dict()
            assert s1.date == base.index[t].date()
            assert 0 < s1.stop < s1.entry_trigger
            targets = [x for x in (s1.target1, s1.target2) if x is not None]
            assert targets == sorted(targets) and all(x > s1.entry_trigger for x in targets)


# ------------------------------------------------------------------- sizing
def test_sizing_risk_based():
    z = size_position(100, 95, SizingConfig(capital=1_000_000, risk_pct=1, max_position_pct=20),
                      target1=110, target2=115)
    # risk budget 10,000 / 5 per share = 2000 shares = 200,000 = exactly 20% cap
    assert z.qty == 2000 and z.risk_amount == 10_000 and z.risk_pct == 1.0
    assert z.rr_target1 == 2 and z.rr_target2 == 3 and not z.capped


def test_sizing_capped_at_max_position():
    z = size_position(100, 99, SizingConfig(capital=1_000_000, risk_pct=1, max_position_pct=20))
    assert z.qty == 2000 and z.capped and z.risk_amount == 2000 and z.risk_pct == 0.2


def test_sizing_rejects_invalid_levels():
    with pytest.raises(ValueError):
        size_position(100, 100, SizingConfig())


# ------------------------------------------------------------------ filters
def test_global_filters():
    cfg = FilterConfig(min_price=50, min_avg_turnover_cr=5, market_filter=True)
    ok_df = ohlcv_from_closes([100] * 30, volume=1_000_000)  # turnover ₹10 Cr
    assert passes_global_filters(ok_df, ScanContext("A"), cfg)[0]
    cheap = ohlcv_from_closes([40] * 30, volume=10_000_000)
    assert passes_global_filters(cheap, ScanContext("A"), cfg)[1].startswith("price")
    thin = ohlcv_from_closes([100] * 30, volume=100_000)
    assert "turnover" in passes_global_filters(thin, ScanContext("A"), cfg)[1]
    bear = ScanContext("A", bench_close=pd.Series(np.linspace(200, 100, 250)))
    assert "market" in passes_global_filters(ok_df, bear, cfg)[1]


def test_anomaly_window():
    df = ohlcv_from_closes([100] * 100)
    near = ScanContext("A", anomaly_dates=(df.index[-10],))
    far = ScanContext("A", anomaly_dates=(df.index[5],))
    assert window_has_anomaly(df, near, 60) and not window_has_anomaly(df, far, 60)


# ------------------------------------------------------------------- runner
def test_scan_universe_end_to_end(store):
    df, _, _ = box_series()
    df["volume"] = 1_000_000  # ~₹20 Cr turnover
    store.upsert_symbols([{"symbol": "BOXY", "universes": "nifty500", "industry": "IT",
                           "name": "Boxy Ltd"}])
    store.upsert_prices("BOXY", df)
    store.upsert_prices("^NSEI", ohlcv_from_closes(np.linspace(100, 130, len(df))))
    from backend.strategies.s16_darvas_box import DarvasBox

    darvas = [DarvasBox()]
    res = scan_universe(store, AppConfig(), darvas, universe="nifty500")
    assert [r.signal.ticker for r in res] == ["BOXY"]
    r = res[0]
    assert r.sector == "IT" and r.sizing["qty"] > 0 and r.signal.features["market_regime"] == "bull"

    # Yahoo sometimes has no index bar for the latest day: the scan must still run
    for i in range(3):
        store.upsert_symbols([{"symbol": f"B{i}", "universes": "nifty500", "industry": "IT",
                               "name": f"B{i}"}])
        store.upsert_prices(f"B{i}", df)
    with store.engine.begin() as con:
        n = con.exec_driver_sql("DELETE FROM prices WHERE symbol='^NSEI' AND date="
                                "(SELECT MAX(date) FROM prices WHERE symbol='^NSEI')").rowcount
    assert n == 1
    again = scan_universe(store, AppConfig(), darvas, universe="nifty500")
    assert {r.signal.ticker for r in again} == {"BOXY", "B0", "B1", "B2"}
    with store.engine.begin() as con:
        con.exec_driver_sql("DELETE FROM prices WHERE symbol LIKE 'B_'")

    # a recorded demerger-style jump inside the lookback suppresses the signal
    store.engine.dispose()
    from backend.data.cleaning import CleanReport
    rep = CleanReport(jumps=[(df.index[-30], -0.6)])
    store.record_anomalies("BOXY", rep, replace=True)
    assert scan_universe(store, AppConfig(), darvas, universe="nifty500") == []
