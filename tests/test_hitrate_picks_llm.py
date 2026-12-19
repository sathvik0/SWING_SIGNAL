"""Historical hit rate, top-picks scoring and the AI-commentary guard rails."""

import pandas as pd
import pytest

from backend.llm import commentary
from backend.picks import score_stock, top_picks
from backend.stats.hitrate import bucket, hit_rate, prepare


def trades(n, rsi=50, atr=2.5, vr=1.0, d200=10, regime="bull", hit_every=2, start="2018-01-01"):
    dates = pd.bdate_range(start, periods=n)
    return pd.DataFrame({
        "signal_date": [d.date().isoformat() for d in dates],
        "features": [{"rsi14": rsi, "atr_pct": atr, "volume_ratio": vr,
                      "dist_200dma_pct": d200}] * n,
        "regime": regime, "hit_t1": [i % hit_every == 0 for i in range(n)],
        "win": [i % 3 != 0 for i in range(n)], "r": 0.1,
    })


FEAT = {"rsi14": 50, "atr_pct": 2.5, "volume_ratio": 1.0, "dist_200dma_pct": 10,
        "market_regime": "bull"}


def test_buckets():
    assert bucket("rsi14", 39.9) == "<40" and bucket("rsi14", 40) == "40-60"
    assert bucket("atr_pct", 5) == ">3.5%" and bucket("volume_ratio", None) is None


def test_hit_rate_exact_match():
    p = prepare(trades(100))
    h = hit_rate(p, FEAT, "2030-01-01", "trend", "trend")
    assert not h["hidden"] and h["sample"] == 100 and h["rate"] == 50.0
    assert "reached Target 1" in h["outcome"] and len(h["matched_on"]) == 5


def test_hit_rate_mean_reversion_outcome_is_profit():
    h = hit_rate(prepare(trades(90)), FEAT, "2030-01-01", "mean_reversion", "mean_reversion")
    assert h["rate"] == pytest.approx(66.7) and "profit" in h["outcome"]


def test_hit_rate_relaxes_features_then_hides():
    mixed = pd.concat([trades(30), trades(30, vr=2.0, start="2019-06-01")], ignore_index=True)
    h = hit_rate(prepare(mixed), FEAT, "2030-01-01", "trend", "trend")
    assert not h["hidden"] and h["sample"] == 60
    assert not any("volume" in m for m in h["matched_on"])  # dropped first
    h = hit_rate(prepare(trades(40)), FEAT, "2030-01-01", "trend", "trend")
    assert h["hidden"] and h["rate"] is None and "40" in h["reason"]
    other_regime = prepare(trades(200, regime="bear"))
    assert hit_rate(other_regime, FEAT, "2030-01-01", "trend", "trend")["hidden"]


def test_hit_rate_uses_only_earlier_signals():
    p = prepare(trades(100))
    h = hit_rate(p, FEAT, p["signal_date"].iloc[60], "trend", "trend")
    assert h["sample"] == 60


# --------------------------------------------------------------- picks
def signal(sym="AAA", strategy="s", exp=0.15, oos=0.1, cat="trend", entry=100.0, stop=95.0):
    return {"ticker": sym, "strategy": strategy, "category": cat, "entry_type": "stop",
            "entry_trigger": entry, "stop": stop, "target1": 110.0, "target2": 115.0,
            "sizing": {"rr_target1": 2.0}, "name": sym, "sector": "IT", "close": 99.0,
            "backtest": {"expectancy_r": exp, "oos_expectancy_r": oos, "profit_factor": 1.3,
                         "base_rate": 30.0, "oos_flag": None},
            "hit_rate": {"hidden": False, "rate": 40.0, "sample": 100}}


ROW = {"s": "AAA", "sec": "IT", "rs3": 90, "rs6": 85, "d50": 5, "d200": 15, "up": True,
       "hi52": -3, "vr": 1.6, "to": 80, "e20": 3}
SEC = {"sec": "IT", "pct": 70, "rs6": 65, "rank": 1, "of": 10}


def test_more_agreeing_strategies_score_higher():
    one = score_stock([signal()], ROW, SEC, True)
    two = score_stock([signal(), signal(strategy="t", exp=0.1)], ROW, SEC, True)
    assert two["score"] > one["score"] and two["positive_edge"] == 2
    assert one["best"]["strategy"] == "s"


def test_penalties_and_eligibility():
    base = score_stock([signal()], ROW, SEC, True)["score"]
    bear = score_stock([signal()], ROW, SEC, False)
    assert bear["score"] == pytest.approx(base - 10) and bear["flags"]
    earn = score_stock([signal()], ROW, SEC, True, earnings_days=3)
    assert earn["score"] == pytest.approx(base - 5)
    assert not score_stock([signal(exp=-0.1, oos=-0.1)], ROW, SEC, True)["eligible"]


def test_best_strategy_levels_are_the_highest_edge():
    s = score_stock([signal(strategy="weak", exp=0.02, oos=0.0, entry=101),
                     signal(strategy="strong", exp=0.2, oos=0.2, entry=102)], ROW, SEC, True)
    assert s["best"]["strategy"] == "strong" and s["best"]["entry_trigger"] == 102


def test_top_picks_ranks_eligible_first():
    sigs = [signal("AAA"), signal("BBB", exp=-0.2, oos=-0.2)]
    rows = {"AAA": ROW, "BBB": {**ROW, "s": "BBB", "rs3": 99, "rs6": 99}}
    picks = top_picks(sigs, rows, {"IT": SEC}, True)
    assert [p["symbol"] for p in picks] == ["AAA", "BBB"] and picks[0]["rank"] == 1


# --------------------------------------------------------------- commentary
def test_commentary_unavailable_without_key(monkeypatch):
    from backend.core.config import AppConfig, get_env

    monkeypatch.setattr(get_env(), "anthropic_api_key", "")
    cfg = AppConfig()
    assert not commentary.available(cfg)
    assert commentary.generate(cfg, {"picks": []}, None, "2026-01-01") is None


def test_commentary_withholds_invented_numbers():
    inp = {"market": {"close": 25728.55}, "picks": [{"symbol": "AAA", "entry": 816.82,
                                                     "stop": 769.53, "score": 73.3}]}
    out = commentary.validate({
        "market_note": "Nifty closed at 25,728.55.",
        "picks": [{"symbol": "AAA", "summary": "Entry 816.82, stop 769.53, score 73.3.",
                   "risk_flags": ["earnings in 5 days"]},
                  {"symbol": "ZZZ", "summary": "not in input", "risk_flags": []}],
        "shortlist": [{"symbol": "AAA", "reason": "Could reach 950 soon."}],
    }, inp)
    assert out["market_note"].startswith("Nifty")
    assert [p["symbol"] for p in out["picks"]] == ["AAA"]
    assert not out["picks"][0].get("withheld")
    assert "withheld" in out["shortlist"][0]["reason"]
    bad = commentary.validate({"market_note": "", "picks": [
        {"symbol": "AAA", "summary": "Target 912.5 looks likely.", "risk_flags": []}],
        "shortlist": []}, inp)
    assert bad["picks"][0]["withheld"]
