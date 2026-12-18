import datetime as dt

import pandas as pd
import pytest

from backend.strategies.base import ScanContext
from backend.strategies.s16_darvas_box import DarvasBox
from tests.fixtures.synthetic import ohlcv_from_closes

CTX = ScanContext(symbol="TEST")


def box_series(pullback=(0.98, 0.96, 0.95, 0.955, 0.965, 0.97), n_trend=280, rate=1.003):
    """Uptrend into a peak (last trend bar), then a pullback that forms a box.

    Returns (df, peak_index, bottom_index). Each bar's open = previous close and
    high/low = max/min(open, close) +/- 0.2%, so the peak bar's high is the box top and
    the lowest pullback close's bar holds the box bottom.
    """
    trend = [100 * rate**i for i in range(n_trend)]
    c0 = trend[-1]
    closes = trend + [c0 * f for f in pullback]
    df = ohlcv_from_closes(closes, spread=0.002)
    # first pullback bar opens below the peak close so the top is unique
    df.iloc[n_trend, df.columns.get_loc("open")] = c0 * 0.99
    df.iloc[n_trend, df.columns.get_loc("high")] = c0 * 0.99 * 1.002
    bottom_i = n_trend + int(pd.Series(pullback).idxmin())
    return df, n_trend - 1, bottom_i


def test_signal_levels_exact():
    df, peak, bot = box_series()
    sig = DarvasBox().scan(df, CTX)
    assert sig is not None
    top, bottom = df["high"].iloc[peak], df["low"].iloc[bot]
    assert sig.features["box_top"] == round(top, 2)
    assert sig.features["box_bottom"] == round(bottom, 2)
    assert sig.features["box_top_date"] == df.index[peak].date().isoformat()
    assert sig.features["box_bottom_date"] == df.index[bot].date().isoformat()
    assert sig.entry_trigger == round(top * 1.001, 2)
    assert sig.stop == round(bottom * 0.999, 2)
    r = sig.entry_trigger - sig.stop
    assert sig.target1 == pytest.approx(sig.entry_trigger + 2 * r, abs=0.011)
    assert sig.target2 == pytest.approx(sig.entry_trigger + 3 * r, abs=0.011)
    assert sig.date == df.index[-1].date() and sig.category == "trend"
    assert sig.entry_type == "stop" and sig.valid_days == 1
    assert 3 <= sig.features["box_depth_pct"] <= 15
    assert "top at the 52-week high" in sig.rationale and "held 6 days" in sig.rationale


def test_equal_low_touch_does_not_break_bottom():
    # bar after the bottom opens at the bottom close -> its low equals the bottom
    df, _, bot = box_series()
    assert df["low"].iloc[bot + 1] == pytest.approx(df["low"].iloc[bot])
    assert DarvasBox().scan(df, CTX).features["box_bottom_date"] == (
        df.index[bot].date().isoformat()
    )


def test_bottom_not_yet_confirmed():
    df, _, bot = box_series()
    assert DarvasBox().scan(df.iloc[: bot + 3], CTX) is None  # held only 2 days
    assert DarvasBox().scan(df.iloc[: bot + 4], CTX) is not None  # held 3 days


def test_top_not_yet_confirmed():
    df, peak, _ = box_series(pullback=(0.97, 0.96, 0.965))
    assert DarvasBox().scan(df.iloc[: peak + 3], CTX) is None


def _append(df, o, h, lo, c):
    nxt = df.index[-1] + pd.offsets.BDay()
    row = pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "adj_close": c,
                        "volume": 1e6}, index=pd.DatetimeIndex([nxt], name="date"))
    return pd.concat([df, row])


def test_breakout_ends_the_setup():
    df, peak, _ = box_series()
    top = df["high"].iloc[peak]
    c = df["close"].iloc[-1]
    assert DarvasBox().scan(_append(df, c, top * 1.01, c * 0.999, top * 1.005), CTX) is None


def test_failed_box_ends_the_setup():
    df, _, bot = box_series()
    bottom = df["low"].iloc[bot]
    c = df["close"].iloc[-1]
    assert DarvasBox().scan(_append(df, c, c, bottom * 0.98, bottom * 0.985), CTX) is None


def test_depth_limits():
    deep, _, _ = box_series(pullback=(0.95, 0.88, 0.80, 0.82, 0.83, 0.84))
    assert DarvasBox().scan(deep, CTX) is None
    assert DarvasBox({"max_depth_pct": 25}).scan(deep, CTX) is not None
    shallow, _, _ = box_series(pullback=(0.995, 0.99, 0.988, 0.99, 0.991, 0.992))
    assert DarvasBox().scan(shallow, CTX) is None


def test_must_be_near_52_week_high():
    df, _, _ = box_series()
    # put a much higher high 150 bars ago
    i = len(df) - 150
    df.iloc[i, df.columns.get_loc("high")] = df["high"].max() * 1.3
    assert DarvasBox().scan(df, CTX) is None
    assert DarvasBox({"near_high_pct": 30}).scan(df, CTX) is not None


def test_200dma_requirement():
    # downtrend, then a box at the end of a sharp 10-bar bounce: near the window high
    # (near_high_pct relaxed) but below the 200 DMA
    closes = [300 * 0.996**i for i in range(270)] + [100 * 1.01**i for i in range(10)]
    c0 = closes[-1]
    closes += [c0 * f for f in (0.98, 0.96, 0.95, 0.955, 0.965, 0.97)]
    df = ohlcv_from_closes(closes, spread=0.002)
    loose = {"near_high_pct": 100, "box_window": 15}
    assert DarvasBox(loose).scan(df, CTX) is None
    assert DarvasBox({**loose, "require_above_200dma": False}).scan(df, CTX) is not None


def test_tighter_atr_stop_mode():
    df, _, _ = box_series(pullback=(0.97, 0.93, 0.90, 0.91, 0.92, 0.93))
    base = DarvasBox().scan(df, CTX)
    tight = DarvasBox({"stop_mode": "tighter_atr", "atr_mult": 1.0}).scan(df, CTX)
    assert tight.stop >= base.stop and tight.entry_trigger == base.entry_trigger


def test_volume_dryup_filter():
    df, peak, _ = box_series()
    df.iloc[peak + 1 :, df.columns.get_loc("volume")] = 3e6  # 3x the 1M average
    # the box spans the top bar (1M) plus 6 bars at 3M
    assert DarvasBox().scan(df, CTX).features["volume_dryup"] == pytest.approx(19 / 7, abs=0.01)
    assert DarvasBox({"max_volume_dryup": 1.0}).scan(df, CTX) is None


def test_insufficient_history_and_bad_params():
    df, _, _ = box_series(n_trend=100)
    assert DarvasBox().scan(df, CTX) is None
    with pytest.raises(ValueError):
        DarvasBox({"no_such_param": 1})


def test_exit_plan_and_info():
    s = DarvasBox()
    assert s.exit_plan().trail == "darvas_box" and s.exit_plan().target1_r == 2.0
    assert s.info()["category"] == "trend" and s.info()["rules"]
    assert isinstance(dt.date.fromisoformat(
        s.scan(box_series()[0], CTX).features["box_top_date"]), dt.date)
