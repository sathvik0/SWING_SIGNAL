"""Futures trade simulation for the F&O strategies: real contract prices, lot sizes, monthly
rollover and dated charges.

A signal at the close of day T is traded from T+1 only:
  * Entry: T+1's opening price of the nearest contract that is still more than
    `roll_sessions` sessions from expiry.
  * First stop: stop_atr x ATR(14) from the entry; ATR is the share's, as of T.
  * Each day the opening price is checked first. A stop or target that is gapped past fills
    at the open. If one day's range touches both, the stop is assumed to come first.
  * Trailing stops move after the close, only in the trade's favour, and count from the next
    day.
  * Time limit: out at the close of the last allowed day (entry day = day 1).
  * Rollover: at the close, `roll_sessions` sessions before expiry, into the next month.
    Stop and target shift by the price gap between the two contracts. Both orders are paid
    for.
Prices are NSE's futures prices. Share prices are used for the signals, the moving average
of the trailing stop and the forward returns, never for a fill.

Quantities are in today's shares: a split changes lot and price together, so value, profit
and charges are unaffected.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from backend.core.config import FuturesConfig, HoldingConfig
from backend.data.fno_frame import FnoStock

CHARGES_FILE = Path(__file__).with_name("charges.yaml")


# ------------------------------------------------------------------ charges
@dataclass(frozen=True)
class Rates:
    exchange: float
    stt_sell: float
    stamp_buy: float
    stamp_sell: float
    sebi: float
    gst: float
    brokerage: float

    def order(self, value: float, sell: bool) -> tuple[float, float]:
        """₹ for one order, as (part that grows with its value, flat part)."""
        g = 1 + self.gst / 100
        tax = self.stt_sell + self.stamp_sell if sell else self.stamp_buy
        return value * ((self.exchange + self.sebi) * g + tax) / 100, self.brokerage * g


@lru_cache
def charge_table() -> tuple[tuple[dt.date, Rates], ...]:
    rows = yaml.safe_load(CHARGES_FILE.read_text(encoding="utf-8"))
    return tuple(sorted((r.pop("from"), Rates(**r)) for r in rows))


def rates_on(day: dt.date) -> Rates:
    t = [r for d, r in charge_table() if d <= day]
    if not t:
        raise ValueError(f"charges.yaml has no rates for {day}")
    return t[-1]


# ------------------------------------------------------------------ one trade
class Skip(Exception):
    """The trade could not be taken. The message is the reason, counted in the report."""


@dataclass
class Path_:
    """What happened to one share of a trade; quantities and charges are added by `settle`."""

    entry_i: int
    exit_i: int
    entry: float  # fills before slippage
    exit: float
    risk: float  # entry to first stop, per share
    lot: float
    reason: str
    legs: list[tuple[int, float, int, float]]  # (day in, price in, day out, price out)
    marks: list[float]  # profit per share at each close from entry to exit, before costs
    mfe: float  # largest move for / against, in R
    mae: float
    rolls: int


def sessions_left(day: np.datetime64, expiry: np.datetime64, cal: np.ndarray) -> int:
    """Trading days from `day` to `expiry`. Exchange holidays are announced beforehand, so
    knowing the calendar is not looking ahead. Past its end, weekdays are counted."""
    if expiry <= cal[-1]:
        return int(np.searchsorted(cal, expiry, "right") - np.searchsorted(cal, day, "right"))
    known = int(np.searchsorted(cal, expiry, "right") - np.searchsorted(cal, day, "right"))
    one = np.timedelta64(1, "D")
    start = max(day, cal[-1]).astype("datetime64[D]") + one
    return known + int(np.busday_count(start, expiry.astype("datetime64[D]") + one))


def walk(s: FnoStock, i: int, side: int, h: HoldingConfig, c: FuturesConfig,
         cal: np.ndarray) -> Path_:
    """Follow a signal of day index `i` through the contract prices."""
    f, fut = s.f, s.fut
    idx = f.index.to_numpy()
    n = len(idx)
    j0 = i + 1
    if j0 >= n:
        raise Skip("no next session yet")
    near = [k for k in range(fut.close.shape[1]) if not np.isnat(fut.expiry[j0, k])
            and sessions_left(idx[j0], fut.expiry[j0, k], cal) > c.roll_sessions]
    if not near:
        raise Skip("no futures price at entry")
    k = near[0]
    entry = fut.open[j0, k]
    if np.isnan(entry):
        raise Skip("no futures price at entry")
    risk = c.stop_atr * float(f["atr14"].iloc[i])
    stop = entry - side * risk
    if not risk > 0 or stop <= 0:
        raise Skip("no usable stop")
    target = entry + side * h.target_r * risk if h.target_r else None
    lot = fut.lot[j0, k]
    if not lot > 0:
        raise Skip("lot size unknown")
    share_close, ema, atr = (f[x].to_numpy() for x in ("close", "ema20", "atr14"))
    legs, marks = [], []
    leg_i, leg_px, done, mfe, mae, rolls = j0, entry, 0.0, 0.0, 0.0, 0
    best = -math.inf  # best close so far in the trade's direction, current contract's level
    trailed = False

    def finish(j: int, px: float, why: str) -> Path_:
        gain = done + side * (px - leg_px)
        legs.append((leg_i, leg_px, j, px))
        marks.append(gain)
        return Path_(j0, j, entry, px, risk, lot, why, legs, marks,
                     max(mfe, gain / risk), min(mae, gain / risk), rolls)

    for j in range(j0, n):
        o, hi, lo, cl = fut.open[j, k], fut.high[j, k], fut.low[j, k], fut.close[j, k]
        held = j - j0 + 1
        if np.isnan(cl) or np.isnat(fut.expiry[j, k]):
            if j == n - 1:
                break
            if held > h.max_days + 5:
                raise Skip("futures prices stop during the trade")
            marks.append(marks[-1] if marks else 0.0)  # no price that day: nothing can fill
            continue
        why_stop = "trailing stop" if trailed else "stop"
        if not np.isnan(o):
            if side * (o - stop) <= 0:
                return finish(j, o, why_stop)
            if target is not None and side * (o - target) >= 0:
                return finish(j, o, "target")
            against, in_favour = (lo, hi) if side > 0 else (hi, lo)
            if side * (against - stop) <= 0:
                return finish(j, stop, why_stop)
            if target is not None and side * (in_favour - target) >= 0:
                return finish(j, target, "target")
            mfe = max(mfe, (done + side * (in_favour - leg_px)) / risk)
            mae = min(mae, (done + side * (against - leg_px)) / risk)
        if held >= h.max_days:
            return finish(j, cl, "time limit")
        left = sessions_left(idx[j], fut.expiry[j, k], cal)
        if left <= c.roll_sessions:
            nxt = fut.close[j, k + 1] if k + 1 < fut.close.shape[1] else np.nan
            if not np.isnan(nxt) and fut.contracts[j, k + 1] > 0:
                done += side * (cl - leg_px)
                legs.append((leg_i, leg_px, j, cl))
                gap = nxt - cl
                stop, best = stop + gap, best + gap * side
                target = target + gap if target is not None else None
                leg_i, leg_px, cl, k, rolls = j, nxt, nxt, k + 1, rolls + 1
            elif left <= 0:
                return finish(j, cl, "expiry")
        marks.append(done + side * (cl - leg_px))
        if h.trail:
            best = max(best, side * cl)
            if h.trail == "ema20":  # the share's average, moved to the contract's price level
                level = ema[j] + (cl - share_close[j])
            else:
                level = side * best - side * c.trail_atr * atr[j]
            if side * (level - stop) > 0:
                stop, trailed = level, True
    raise Skip("still open at the end of the period")


@dataclass
class Money:
    qty: float
    gross: float  # ₹ before all costs
    slippage: float
    charges: float
    net: float
    r: float  # net, as a multiple of the ₹ risked


def settle(p: Path_, qty: float, side: int, dates: pd.DatetimeIndex, slippage_bps: float,
           rates: Rates | None = None) -> Money:
    """₹ result of `qty` shares. `rates` = None uses the charges in force on each day."""
    slip = slippage_bps / 1e4
    gross = slipped = charges = 0.0
    for a, pa, b, pb in p.legs:
        gross += side * (pb - pa) * qty
        for day, px, sell in ((a, pa, side < 0), (b, pb, side > 0)):
            r = rates or rates_on(dates[day].date())
            v, flat = r.order(px * qty, sell)
            charges += v + flat
            slipped += px * qty * slip
    net = gross - slipped - charges
    return Money(qty, gross, slipped, charges, net, net / (p.risk * qty))


# ------------------------------------------------------------------ all trades
def run_profile(
    stocks: dict[str, FnoStock], sig: dict[str, pd.Series], h: HoldingConfig, c: FuturesConfig,
    capital: float, cal: np.ndarray, regime: pd.Series,
) -> tuple[pd.DataFrame, dict[str, list[float]], pd.DataFrame]:
    """Every trade of one holding profile, each sized to risk `risk_pct` of `capital`, one at
    a time per stock. Returns (trades, daily marks by trade id, skipped signals)."""
    rows, marks, skipped = [], {}, []
    today = charge_table()[-1][1]
    for sym, s in stocks.items():
        g = sig[sym]
        idx = s.f.index
        busy = -1
        for i in np.flatnonzero(g.to_numpy()):
            side = int(g.iloc[i])
            base = {"symbol": sym, "signal_date": idx[i], "side": side}
            if i < busy:  # still in the previous trade at this close
                skipped.append({**base, "reason": "already in this stock"})
                continue
            try:
                if c.exclude_banned and i + 1 < len(idx) and s.f["banned"].iloc[i + 1]:
                    raise Skip("in the F&O ban period")
                p = walk(s, i, side, h, c, cal)
                if any(idx[i] < e <= idx[p.exit_i] for e in s.events):
                    raise Skip("demerger or rights issue during the trade")
                lots = math.floor(capital * c.risk_pct / 100 / (p.risk * p.lot) + 1e-9)
                if lots < 1:
                    raise Skip("one lot risks more than the limit")
            except Skip as e:
                skipped.append({**base, "reason": str(e)})
                continue
            busy = p.exit_i
            qty = lots * p.lot
            m = settle(p, qty, side, idx, c.slippage_bps)
            t = settle(p, qty, side, idx, c.slippage_bps, today)
            tid = f"{sym}-{idx[i].date()}"
            marks[tid] = p.marks
            rows.append({
                "id": tid, "symbol": sym, "side": side, "signal_date": idx[i],
                "entry_date": idx[p.entry_i], "exit_date": idx[p.exit_i], "entry": p.entry,
                "exit": p.exit, "risk": p.risk, "lot": p.lot, "lots": lots,
                "value": p.entry * qty, "gross": m.gross, "slippage": m.slippage,
                "charges": m.charges, "net": m.net, "r": m.r,
                "gross_r": m.gross / (p.risk * qty), "r_today": t.r,
                "ret_pct": m.net / (p.entry * qty) * 100, "hold_days": p.exit_i - p.entry_i + 1,
                "exit_reason": p.reason, "win": m.net > 0, "hit_t1": p.reason == "target",
                "mfe": p.mfe, "mae": p.mae, "rolls": p.rolls,
                "regime": str(regime.asof(idx[i])),
                "turnover_cr": float(s.f["turnover_cr"].iloc[i]),
            })
    return pd.DataFrame(rows), marks, pd.DataFrame(
        skipped, columns=["symbol", "signal_date", "side", "reason"])


# ------------------------------------------------------------------ portfolio
def portfolio(trades: pd.DataFrame, marks: dict[str, list[float]], days: pd.DatetimeIndex,
              stock_days: dict[str, pd.DatetimeIndex], c: FuturesConfig, capital: float) -> dict:
    """One account taking the trades in date order, the most traded stock first when several
    come on one day. Each is sized on the account's value at the previous close. Open trades
    are valued at every close, so the drawdown includes losses not yet taken."""
    out = {"taken": 0, "not_taken": 0, "cagr_pct": None, "max_drawdown_pct": None,
           "final_equity": round(capital), "equity_curve": [], "avg_open": None}
    if trades.empty or len(days) < 2:
        return out
    by_day: dict[pd.Timestamp, list] = {}
    for t in trades.sort_values(["entry_date", "turnover_cr"],
                                ascending=[True, False]).itertuples():
        by_day.setdefault(t.entry_date, []).append(t)
    cash, equity = capital, capital
    held: dict[str, dict] = {}
    curve, n_open = [], []
    for d in days:
        for t in by_day.get(d, []):
            lots = math.floor(equity * c.risk_pct / 100 / (t.risk * t.lot) + 1e-9)
            used = sum(x["value"] for x in held.values())
            value = lots * t.lot * t.entry
            room = equity * c.max_exposure_x - used
            if value > room:
                lots = math.floor(max(room, 0) / (t.lot * t.entry))
                value = lots * t.lot * t.entry
            if lots < 1 or len(held) >= c.max_open_positions:
                out["not_taken"] += 1
                continue
            out["taken"] += 1
            held[t.id] = {"value": value, "share": lots / t.lots, "t": t,
                          "pos": stock_days[t.symbol].get_loc(d)}
        open_gain = 0.0
        for key, x in list(held.items()):
            t = x["t"]
            if d >= t.exit_date:
                cash += t.net * x["share"]
                del held[key]
                continue
            q = t.lot * t.lots * x["share"]
            k = stock_days[t.symbol].searchsorted(d, "right") - 1 - x["pos"]
            open_gain += marks[key][min(k, len(marks[key]) - 1)] * q
        equity = cash + open_gain
        curve.append(equity)
        n_open.append(len(held))
    eq = pd.Series(curve, index=days)
    peak = np.maximum(eq.cummax(), capital)
    yrs = max((days[-1] - days[0]).days / 365.25, 1e-9)
    final = float(eq.iloc[-1])
    step = max(1, len(eq) // 250)
    pts = pd.concat([eq.iloc[::step], eq.iloc[-1:]])
    pts = pts[~pts.index.duplicated()]
    return {**out, "final_equity": round(final), "avg_open": round(float(np.mean(n_open)), 1),
            "cagr_pct": round(((final / capital) ** (1 / yrs) - 1) * 100, 2) if final > 0
            else -100.0,
            "max_drawdown_pct": round(float((eq / peak - 1).min()) * 100, 1),
            "equity_curve": [[x.date().isoformat(), round(float(v))] for x, v in pts.items()]}
