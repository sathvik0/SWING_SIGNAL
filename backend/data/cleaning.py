"""OHLCV sanitisation. Never forward-fills: a missing day simply has no bar."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend.data.providers.base import OHLCV_COLUMNS


@dataclass
class CleanReport:
    dropped_bad_close: int = 0
    dropped_placeholder: int = 0
    dropped_duplicates: int = 0
    dropped_glitches: int = 0  # bars on a different price scale that revert within 3 bars
    repaired_hilo: int = 0
    filled_ohl: int = 0
    suspicious_jumps: list[str] = field(default_factory=list)
    # (date, ratio) of split/bonus-like gaps the source had not adjusted; history before
    # each date was divided by ratio (prices) / multiplied by ratio (volume)
    auto_adjusted: list[tuple[pd.Timestamp, float]] = field(default_factory=list)
    # (date, close-to-close move) of large moves left as-is (demergers, relistings, crashes)
    jumps: list[tuple[pd.Timestamp, float]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(
            [
                self.dropped_bad_close,
                self.dropped_placeholder,
                self.dropped_duplicates,
                self.dropped_glitches,
                self.repaired_hilo,
                self.filled_ohl,
                self.auto_adjusted,
            ]
        )


# Price ratios produced by common NSE corporate actions:
# bonus a:b -> (a+b)/b  (1:4=1.25, 1:2=1.5, 1:1=2, 3:2=2.5, 2:1=3, 3:1=4, 4:1=5)
# split     -> old FV / new FV (2, 2.5, 5, 10, 20)
COMMON_RATIOS = (1.25, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 10.0, 20.0)


def detect_unadjusted_actions(
    df: pd.DataFrame, min_move: float = 0.3, tol: float = 0.03, close_tol: float = 0.10
) -> list[tuple[pd.Timestamp, float]]:
    """Find overnight gaps that look like an unadjusted split/bonus (or consolidation).

    A gap qualifies when |open / prev_close - 1| > min_move AND prev_close / open is
    within `tol` of a common corporate-action ratio (or its inverse), AND the day's
    close confirms it (prev_close / close within `close_tol` of the same ratio): after a
    real split the whole session trades at the new scale, whereas a crash that merely
    opens near a split-like level (e.g. CGPOWER, 14 Feb 2019) recovers intraday.
    Returns the matched ratio so prices before the date can be divided by it.
    """
    if len(df) < 2:
        return []
    prev_close = df["close"].shift(1)
    ratio = prev_close / df["open"]
    close_ratio = prev_close / df["close"]
    events = []
    for d in ratio.index[(df["open"] / prev_close - 1).abs() > min_move]:
        r = float(ratio.loc[d])
        mag = r if r >= 1 else 1 / r
        nice = min(COMMON_RATIOS, key=lambda c: abs(mag / c - 1))
        if abs(mag / nice - 1) > tol:
            continue
        target = nice if r >= 1 else 1 / nice
        if abs(float(close_ratio.loc[d]) / target - 1) > close_tol:
            continue
        events.append((d, target))
    return events


def find_scale_glitches(
    df: pd.DataFrame,
    events: list[tuple[pd.Timestamp, float]],
    max_bars: int = 3,
    tol: float = 0.03,
) -> pd.DatetimeIndex:
    """Bars served on the wrong price scale (e.g. Yahoo's Muhurat-session bars at the
    pre-bonus scale): a split-like gap that reverses within `max_bars` bars."""
    pos = {d: df.index.get_loc(d) for d, _ in events}
    bad: list[pd.Timestamp] = []
    i = 0
    while i < len(events) - 1:
        (d1, r1), (d2, r2) = events[i], events[i + 1]
        if pos[d2] - pos[d1] <= max_bars and abs(r1 * r2 - 1) <= tol:
            bad.extend(df.index[pos[d1] : pos[d2]])
            i += 2
        else:
            i += 1
    return pd.DatetimeIndex(bad)


def apply_split_adjustments(
    df: pd.DataFrame, events: list[tuple[pd.Timestamp, float]]
) -> pd.DataFrame:
    out = df.copy()
    for d, r in events:
        before = out.index < d
        for col in ("open", "high", "low", "close", "adj_close"):
            out.loc[before, col] = out.loc[before, col] / r
        out.loc[before, "volume"] = out.loc[before, "volume"] * r
    return out


def clean_ohlcv(
    df: pd.DataFrame,
    *,
    is_index: bool = False,
    jump_threshold: float = 0.5,
    fix_unadjusted: bool = True,
) -> tuple[pd.DataFrame, CleanReport]:
    """Return a cleaned copy and a report of what was changed.

    - normalises the index to tz-naive midnight dates, sorted, unique
    - drops rows with missing/non-positive close
    - fills missing open/high/low from close (Yahoo occasionally omits them)
    - drops Yahoo's zero-volume holiday placeholders (O=H=L=C, volume 0) for equities
    - repairs high/low so that low <= open, close <= high
    - back-adjusts split/bonus gaps the source forgot to adjust (see
      detect_unadjusted_actions), so history is continuous
    - flags (does not alter) remaining single-day moves above `jump_threshold`
      (demergers, relistings, genuine crashes); callers store them as anomalies
    """
    rep = CleanReport()
    if df.empty:
        return df.reindex(columns=OHLCV_COLUMNS).copy(), rep

    out = df.copy()
    for col in OHLCV_COLUMNS:
        if col not in out.columns:
            out[col] = np.nan
    out = out[OHLCV_COLUMNS].astype("float64")

    idx = pd.DatetimeIndex(out.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    out.index = idx.normalize()
    out.index.name = "date"
    out = out.sort_index()

    dup = out.index.duplicated(keep="last")
    rep.dropped_duplicates = int(dup.sum())
    out = out[~dup]

    bad = out["close"].isna() | (out["close"] <= 0)
    rep.dropped_bad_close = int(bad.sum())
    out = out[~bad]

    for col in ("open", "high", "low"):
        missing = out[col].isna() | (out[col] <= 0)
        rep.filled_ohl += int(missing.sum())
        out.loc[missing, col] = out.loc[missing, "close"]
    out["adj_close"] = out["adj_close"].where(out["adj_close"] > 0, out["close"])
    out["volume"] = out["volume"].fillna(0).clip(lower=0)

    if not is_index:
        flat = (out["high"] == out["low"]) & (out["open"] == out["close"]) & (out["volume"] == 0)
        rep.dropped_placeholder = int(flat.sum())
        out = out[~flat]

    body_hi = out[["open", "close", "high", "low"]].max(axis=1)
    body_lo = out[["open", "close", "high", "low"]].min(axis=1)
    needs = (out["high"] != body_hi) | (out["low"] != body_lo)
    rep.repaired_hilo = int(needs.sum())
    out["high"] = body_hi
    out["low"] = body_lo

    if fix_unadjusted and not is_index:
        glitches = find_scale_glitches(out, detect_unadjusted_actions(out))
        rep.dropped_glitches = len(glitches)
        out = out.drop(glitches)
        rep.auto_adjusted = detect_unadjusted_actions(out)
        if rep.auto_adjusted:
            out = apply_split_adjustments(out, rep.auto_adjusted)

    ret = out["close"].pct_change()
    for d in ret[ret.abs() > jump_threshold].index:
        rep.jumps.append((d, float(ret.loc[d])))
        rep.suspicious_jumps.append(f"{d.date()}: {ret.loc[d]:+.0%} move")

    return out, rep


def find_gaps(index: pd.DatetimeIndex, max_calendar_days: int = 10) -> list[tuple]:
    """Return (from, to) date pairs where consecutive bars are further apart than allowed.

    Weekends + NSE holiday clusters rarely exceed 5 calendar days; longer gaps usually
    mean a trading suspension or missing data in the source.
    """
    if len(index) < 2:
        return []
    deltas = index.to_series().diff().dt.days
    gaps = deltas[deltas > max_calendar_days]
    prev = index.to_series().shift(1)
    return [(prev.loc[d].date(), d.date()) for d in gaps.index]
