import numpy as np
import pandas as pd
import pytest

from backend.data.cleaning import clean_ohlcv, find_gaps
from tests.fixtures.synthetic import ohlcv_from_closes


def test_clean_passthrough_of_good_data():
    df = ohlcv_from_closes([100, 101, 102])
    out, rep = clean_ohlcv(df)
    assert not rep.changed
    pd.testing.assert_frame_equal(out, df, check_freq=False)


def test_clean_drops_bad_and_placeholder_rows_and_repairs():
    df = ohlcv_from_closes([100, 101, 102, 103, 104])
    df.iloc[1, df.columns.get_loc("close")] = np.nan          # bad close
    df.iloc[2, :4] = 102.0                                     # holiday placeholder ...
    df.iloc[2, df.columns.get_loc("volume")] = 0               # ... zero volume
    df.iloc[3, df.columns.get_loc("high")] = 50                # high below close
    df.iloc[4, df.columns.get_loc("open")] = np.nan            # missing open
    df = pd.concat([df, df.iloc[[-1]]])                        # duplicate date
    out, rep = clean_ohlcv(df)
    assert rep.dropped_bad_close == 1 and rep.dropped_placeholder == 1
    assert rep.dropped_duplicates == 1 and rep.filled_ohl == 1 and rep.repaired_hilo >= 1
    assert len(out) == 3
    assert (out["high"] >= out[["open", "close"]].max(axis=1)).all()
    assert (out["low"] <= out[["open", "close"]].min(axis=1)).all()
    assert out.index.is_monotonic_increasing and out.index.is_unique


def test_index_keeps_zero_volume_rows():
    df = ohlcv_from_closes([100, 100, 100], spread=0.0, volume=0)
    out, rep = clean_ohlcv(df, is_index=True)
    assert len(out) == 3 and rep.dropped_placeholder == 0


def test_tz_aware_index_normalised():
    df = ohlcv_from_closes([1, 2])
    df.index = df.index.tz_localize("Asia/Kolkata") + pd.Timedelta(hours=9, minutes=15)
    out, _ = clean_ohlcv(df)
    assert out.index.tz is None and (out.index == out.index.normalize()).all()


def test_suspicious_jump_flagged_not_altered():
    out, rep = clean_ohlcv(ohlcv_from_closes([100, 100, 50, 50]))
    assert len(rep.suspicious_jumps) == 0  # -50% is exactly the threshold, not above
    out, rep = clean_ohlcv(ohlcv_from_closes([100, 100, 20, 20]))
    assert len(rep.suspicious_jumps) == 1 and out["close"].iloc[2] == 20


def test_find_gaps():
    idx = pd.DatetimeIndex(["2024-01-01", "2024-01-02", "2024-02-01", "2024-02-02"])
    expected = (pd.Timestamp("2024-01-02").date(), pd.Timestamp("2024-02-01").date())
    assert find_gaps(idx) == [expected]


def _with_unadjusted_bonus(ratio=4.0):
    """Prices ~1200 that drop to ~300 overnight (3:1 bonus the source did not adjust)."""
    closes = [1200, 1210, 1240, 1240 / ratio * 1.005, 312, 315]
    df = ohlcv_from_closes(closes, volume=[100, 100, 100, 400, 400, 400])
    df.iloc[3, df.columns.get_loc("open")] = 1240 / ratio
    return df


def test_unadjusted_bonus_is_back_adjusted():
    out, rep = clean_ohlcv(_with_unadjusted_bonus(4.0))
    assert [r for _, r in rep.auto_adjusted] == [4.0]
    assert out["close"].iloc[2] == pytest.approx(310)            # 1240 / 4
    assert out["volume"].iloc[0] == 400                           # volume scaled up
    assert out["close"].pct_change().abs().max() < 0.05 and not rep.jumps


def test_consolidation_is_back_adjusted():
    df = ohlcv_from_closes([10, 10.2, 10.1, 101, 102])
    df.iloc[3, df.columns.get_loc("open")] = 101
    out, rep = clean_ohlcv(df)
    assert [round(r, 3) for _, r in rep.auto_adjusted] == [0.1]
    assert out["close"].iloc[0] == pytest.approx(100)


def test_demerger_like_drop_is_flagged_not_adjusted():
    df = ohlcv_from_closes([740, 739, 773, 271, 275])  # ratio 2.85: not a split ratio
    out, rep = clean_ohlcv(df)
    assert not rep.auto_adjusted and len(rep.jumps) == 1
    assert out["close"].iloc[0] == 740


def test_index_never_auto_adjusted():
    _, rep = clean_ohlcv(_with_unadjusted_bonus(), is_index=True)
    assert not rep.auto_adjusted


def test_scale_glitch_bars_are_dropped_not_adjusted():
    # one bar served at the pre-bonus (2x) scale, like Yahoo's Muhurat-session bars
    df = ohlcv_from_closes([920, 915, 1850, 921, 925])
    df.iloc[2, df.columns.get_loc("open")] = 1840
    df.iloc[3, df.columns.get_loc("open")] = 925
    out, rep = clean_ohlcv(df)
    assert rep.dropped_glitches == 1 and not rep.auto_adjusted
    assert out["close"].tolist() == [920, 915, 921, 925]


def test_crash_opening_near_split_ratio_is_not_adjusted():
    # CGPOWER 14-Feb-2019: opened -35% (prev/open ~1.54) but closed only -14%
    df = ohlcv_from_closes([34.9, 34.3, 33.7, 28.9, 29.3])
    df.iloc[3, df.columns.get_loc("open")] = 21.9
    out, rep = clean_ohlcv(df)
    assert not rep.auto_adjusted and out["close"].iloc[0] == 34.9
