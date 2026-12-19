"""Monte Carlo maths and the phase 2 model's walk-forward discipline."""

import numpy as np
import pandas as pd
import pytest

from backend.backtest.montecarlo import (
    bootstrap_year,
    longest_losing_streak,
    max_drawdown,
    monte_carlo,
    reshuffle,
    trade_factors,
)
from backend.core.config import AppConfig


def test_trade_factors_respect_risk_and_cap():
    t = pd.DataFrame({"entry": [100.0, 100.0], "risk": [5.0, 1.0], "ret_pct": [-5.0, 10.0]})
    f = trade_factors(t, risk_pct=1.0, max_position_pct=20.0)
    # stop 5% away, 1% risk -> 20% of equity; losing the full stop costs 1% of equity
    assert f[0] == pytest.approx(0.99)
    # stop 1% away would be 100% of equity, capped at 20%: +10% move -> +2%
    assert f[1] == pytest.approx(1.02)


def test_max_drawdown_and_streak():
    paths = np.cumprod(np.array([[1.1, 0.9, 0.9, 1.2], [1.0, 1.0, 1.0, 1.0]]), axis=1)
    dd = max_drawdown(paths)
    assert dd[0] == pytest.approx((1.1 * 0.81 / 1.1 - 1) * 100)
    assert dd[1] == 0
    assert list(longest_losing_streak(np.array([[1, 1, 0, 1, 1, 1], [0, 0, 0, 0, 0, 0]],
                                                dtype=bool))) == [3, 0]


def test_reshuffle_keeps_final_equity_and_reports_actual():
    rng = np.random.default_rng(0)
    f = 1 + rng.normal(0.002, 0.01, 300)
    f[100:120] = 0.98  # a cluster of losses
    res = reshuffle(f, 500, np.random.default_rng(1))
    assert res["actual_losing_streak"] >= 20
    # clustered losses -> the real drawdown is worse than almost every random order
    assert res["pct_runs_worse_dd"] < 5
    assert res["max_dd_pct"]["p5"] <= res["max_dd_pct"]["p50"] <= res["max_dd_pct"]["p95"] <= 0


def _trades(n=600, seed=0, edge=0.5):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2016-01-01", periods=n * 3)[::3][:n]
    r = rng.normal(edge, 1.0, n)
    return pd.DataFrame({
        "symbol": "AAA", "entry_date": days.date.astype(str),
        "exit_date": (days + pd.Timedelta(days=5)).date.astype(str),
        "entry": 100.0, "risk": 5.0, "ret_pct": r * 5, "rs6": 50.0,
    })


def test_bootstrap_year_shapes_and_order():
    t = _trades()
    f = trade_factors(t, 1.0, 20.0)
    y = bootstrap_year(t, f, 1000, np.random.default_rng(2))
    assert len(y["fan"]) == 13 and y["fan"][0]["p50"] == 0
    r = y["return_pct"]
    assert r["p5"] < r["p50"] < r["p95"]
    assert r["p50"] > 0 and y["prob_losing_year_pct"] < 50  # positive-edge trades
    assert all(v <= 0 for v in y["max_dd_pct"].values())


def test_monte_carlo_end_to_end_is_reproducible():
    t = _trades()
    a = monte_carlo(t, AppConfig(), pd.Timestamp("2016-01-01"), pd.Timestamp("2023-12-31"),
                    runs=300)
    b = monte_carlo(t, AppConfig(), pd.Timestamp("2016-01-01"), pd.Timestamp("2023-12-31"),
                    runs=300)
    assert a == b
    assert a["trades_taken"] == len(t)  # one position at a time, never blocked
    assert monte_carlo(t.iloc[:10], AppConfig(), pd.Timestamp("2016-01-01"),
                       pd.Timestamp("2017-01-01")) is None


# ---------------------------------------------------------------- phase 2 model
ml = pytest.importorskip("backend.ml.model")
if not ml.available():
    pytest.skip("lightgbm / scikit-learn not installed", allow_module_level=True)


def _model_data(n=9000, informative=True, seed=0):
    rng = np.random.default_rng(seed)
    sig = pd.Series(pd.bdate_range("2016-01-01", "2025-12-31")).sample(
        n, replace=True, random_state=seed).sort_values().reset_index(drop=True)
    rsi = rng.uniform(10, 90, n)
    strat = rng.choice(["a", "b"], n)
    base = np.where(strat == "a", 0.35, 0.6)
    p = np.clip(base + (0.008 * (rsi - 50) if informative else 0), 0.02, 0.98)
    y = (rng.random(n) < p).astype(int)
    return pd.DataFrame({
        "rsi14": rsi, "atr_pct": rng.uniform(1, 5, n), "volume_ratio": rng.uniform(0.5, 2, n),
        "dist_200dma_pct": rng.uniform(0, 30, n), "pct_from_52w_high": rng.uniform(0, 30, n),
        "stop_pct": rng.uniform(2, 8, n), "rs6": rng.uniform(0, 100, n),
        "bull": rng.integers(0, 2, n).astype(float), "strategy": strat,
        "signal_date": sig, "exit_date": sig + pd.Timedelta(days=10),
        "y": y, "r": np.where(y == 1, 1.0, -1.0),
    })


def test_walk_forward_trains_only_on_closed_trades(monkeypatch):
    data = _model_data(4000)
    seen = []
    orig = ml.Calibrated.fit

    def spy(self, train, seed=0):
        seen.append((seed, train["exit_date"].max()))
        return orig(self, train, seed)

    monkeypatch.setattr(ml.Calibrated, "fit", spy)
    wf = ml.walk_forward(data)
    assert wf["folds"]
    for year, last_exit in seen:
        assert last_exit < pd.Timestamp(year, 1, 1)
    years = {f["year"] for f in wf["folds"]}
    assert set(wf["oof"]["signal_date"].dt.year) == years


def test_model_finds_real_signal_and_not_noise():
    good = ml.summarize(ml.walk_forward(_model_data(informative=True))["oof"])
    noise = ml.summarize(ml.walk_forward(_model_data(informative=False, seed=1))["oof"])
    assert good["skill_pct"] > 2 and good["within_strategy_auc"] > 0.6
    assert noise["skill_pct"] < 1 and abs(noise["within_strategy_auc"] - 0.5) < 0.05
    for c in good["calibration"]:
        assert abs(c["predicted"] - c["observed"]) < 0.12


def test_signal_frame_matches_training_columns():
    sig = [{"ticker": "AAA", "date": "2026-12-18", "strategy": "a", "entry_trigger": 100.0,
            "stop": 95.0, "features": {"rsi14": 55, "atr_pct": 2.0, "volume_ratio": 1.1,
                                       "dist_200dma_pct": 8.0}}]
    f = ml.signal_frame(sig, {"AAA": {"rs6": 70, "hi52": -4.0}}, True, {"AAA": "IT"})
    assert list(f.columns) == ml.FEATURES
    assert f.iloc[0]["stop_pct"] == pytest.approx(5.0)
    assert f.iloc[0]["pct_from_52w_high"] == pytest.approx(4.0)
    model = ml.Calibrated({"strategy": ["a", "b"]}).fit(_model_data(3000))
    p = model.predict(f)
    assert 0 <= p[0] <= 1
