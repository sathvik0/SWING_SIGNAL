"""Intraday setups: the rules, and the simulator that both the backtest and the live page use.

Every setup produces a plan with a side, an entry, a stop and a target. Two entry types:
  stop    a known level: enter when price trades through it (breakouts)
  signal  a pattern that completes at a bar's close: enter at the open one full bar later
          (5 minutes for the page to refresh and for you to act)

Rules shared by all of them, chosen so the backtest only counts trades that could really be
taken from the page:
  * entries 09:45-13:30 only. A level already crossed before 09:45 is "missed", not a trade.
  * no chasing: if price has jumped more than 0.25R past the planned entry, skip it.
  * the stop is 0.3%-2% away: tighter and costs eat the trade, wider and the target is out
    of reach in one day.
  * everything is closed at 15:15.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import numpy as np
import pandas as pd

from backend import indicators as ind

BAR_MIN = 5
OR_END = dt.time(9, 30)
FIRST_HOUR_END = dt.time(10, 15)
ENTRY_FROM = dt.time(9, 45)
LAST_ENTRY = dt.time(13, 30)
EXIT_AT = dt.time(15, 15)

PARAMS = {
    "gap_pct": 1.0, "cpr_narrow_pct": 0.25, "max_or_pct": 2.0, "pdh_stop_atr": 0.4,
    "pdh_near_pct": 1.5, "target_r": 2.0, "t1_r": 1.0,
    "max_chase_r": 0.25, "min_risk_pct": 0.3, "max_risk_pct": 2.0, "min_reward_r": 1.0,
    "vwap_side_bars": 6, "stretch_atr": 0.6, "fail_bars": 6, "sweep_bars": 6,
    "gap_fill_min_pct": 0.5, "gap_fill_max_pct": 2.0, "st_period": 10, "st_mult": 3.0,
}

SEGMENTS = {
    "breakout": {"name": "Breakout",
                 "plain": "Price breaks out of a range and keeps going. Fewer wins, bigger "
                          "winners."},
    "trend": {"name": "Trend / VWAP",
              "plain": "Join a move that is already under way, after a pause or a turn."},
    "reversal": {"name": "Reversal",
                 "plain": "Price has gone too far or a breakout has failed; trade the move "
                          "back."},
}

SETUPS: dict[str, dict[str, str]] = {
    "orb": {
        "name": "Opening-range breakout", "segment": "breakout",
        "rule": "Yesterday was a quiet day (narrowest range in 7 days, or inside the day "
                "before). Break of the 09:15-09:30 range in the daily trend direction. "
                "SL: other side of the range. Target: twice the risk."},
    "pdh_pdl": {
        "name": "Previous-day high/low breakout", "segment": "breakout",
        "rule": "Uptrend: buy the first break of yesterday's high. Downtrend: short the first "
                "break of yesterday's low. SL: 0.4x daily ATR. Target: twice the risk."},
    "gap_go": {
        "name": "Gap and go", "segment": "breakout",
        "rule": "Opens 1%+ beyond yesterday's close in the trend direction and the first 15 "
                "minutes keep going. Break of the opening range. SL: other side. "
                "Target: twice the risk."},
    "first_hour": {
        "name": "First-hour breakout", "segment": "breakout",
        "rule": "Break of the 09:15-10:15 range in the daily trend direction. SL: middle of "
                "that range. Target: twice the risk."},
    "cpr": {
        "name": "Narrow-CPR trend day", "segment": "trend",
        "rule": "Yesterday's central pivot range is under 0.25% of price and the stock opens on "
                "the trend side of it. Break of the opening range. SL: other side. "
                "Target: twice the risk."},
    "vwap_pullback": {
        "name": "VWAP pullback", "segment": "trend",
        "rule": "Price has held one side of VWAP for 30 minutes in the daily trend direction, "
                "dips to VWAP and closes back on the trend side. SL: just past the dip. "
                "Target: twice the risk."},
    "supertrend_5m": {
        "name": "Supertrend flip (5-min)", "segment": "trend",
        "rule": "Supertrend(10,3) on 5-minute bars flips to the daily trend direction with "
                "price on the same side of VWAP. SL: the Supertrend line. Target: twice the risk."},
    "vwap_fade": {
        "name": "VWAP stretch reversal", "segment": "reversal",
        "rule": "Price is stretched 0.6x daily ATR or more from VWAP at a fresh day high/low, "
                "then a bar closes beyond the previous bar the other way. SL: just past the "
                "extreme. Target: VWAP."},
    "orb_fail": {
        "name": "Failed opening breakout", "segment": "reversal",
        "rule": "Price breaks the opening range but closes back inside within 30 minutes, and "
                "the daily trend does not support the break. SL: just past the false break. "
                "Target: the other side of the range."},
    "liquidity_sweep": {
        "name": "Liquidity sweep", "segment": "reversal",
        "rule": "Price opens inside yesterday's range, breaks yesterday's high or low (taking "
                "out the stops there), then closes back inside within 30 minutes, and the "
                "daily trend does not support the break. Trade back inside. SL: just past the "
                "sweep. Target: twice the risk."},
    "gap_fill": {
        "name": "Gap fill", "segment": "reversal",
        "rule": "Opens 0.5-2% away from yesterday's close and the first 15 minutes move back "
                "towards it. Break of the opening range on that side. SL: other side. Target: "
                "yesterday's close."},
}


# ------------------------------------------------------------------ one day of bars
class Day:
    """One session of 5-minute bars as arrays, with VWAP and Supertrend per bar."""

    def __init__(self, bars: pd.DataFrame, st_dir=None, st_line=None):
        self.o, self.h, self.lo, self.c = (bars[k].to_numpy(float)
                                           for k in ("open", "high", "low", "close"))
        self.v = bars["volume"].fillna(0).to_numpy(float)
        self.t = [x.time() for x in bars.index]
        self.hm = [x.strftime("%H:%M") for x in self.t]
        self.n = len(self.c)
        tp = (self.h + self.lo + self.c) / 3
        cv = np.cumsum(self.v)
        with np.errstate(invalid="ignore", divide="ignore"):
            # no volume yet: fall back to the running average price
            self.vwap = np.where(cv > 0, np.cumsum(tp * self.v) / cv,
                                 np.cumsum(tp) / np.arange(1, self.n + 1))
        self.st_dir = np.full(self.n, np.nan) if st_dir is None else np.asarray(st_dir, float)
        self.st_line = np.full(self.n, np.nan) if st_line is None else np.asarray(st_line, float)

    def idx(self, t: dt.time) -> int:
        """First bar starting at or after `t` (n if none)."""
        return next((i for i, x in enumerate(self.t) if x >= t), self.n)


def split_days(bars: pd.DataFrame, only: dt.date | None = None) -> dict[dt.date, Day]:
    """Sessions of one symbol. Supertrend runs across days, so it is warmed up at the open."""
    st = ind.supertrend(bars.high, bars.low, bars.close, PARAMS["st_period"], PARAMS["st_mult"])
    dates = bars.index.date
    out = {}
    for d in sorted(set(dates)) if only is None else [only]:
        m = dates == d
        if m.any():
            out[d] = Day(bars[m], st.direction.to_numpy()[m], st.line.to_numpy()[m])
    return out


def cpr(h: float, lo: float, c: float) -> dict[str, float]:
    p = (h + lo + c) / 3
    bc = (h + lo) / 2
    tc = 2 * p - bc
    top, bot = max(tc, bc), min(tc, bc)
    return {"pivot": p, "tc": top, "bc": bot, "width_pct": (top - bot) / p * 100,
            "r1": 2 * p - lo, "s1": 2 * p - h}


def opening(day: Day) -> dict[str, float] | None:
    """Opening range (09:15-09:30) and the price at 09:30; None until those bars are in."""
    k = day.idx(OR_END)
    if k == 0 or (k == day.n and k < 3):
        return None
    return {"open": day.o[0], "or_high": day.h[:k].max(), "or_low": day.lo[:k].min(),
            "or_close": day.c[k - 1]}


# ------------------------------------------------------------------ setups -> plans
def plans_for_day(ctx: dict, prev: dict, day: Day, p: dict = PARAMS) -> list[dict[str, Any]]:
    """Every plan the setups give for one stock so far today. `ctx` is yesterday's daily
    context (trend, nr7, inside, atr_pct), `prev` yesterday's high/low/close. Signal plans use
    only bars up to the signal's close."""
    op = opening(day)
    if op is None:
        return []
    out: list[dict[str, Any]] = []
    trend = {"up": 1, "down": -1}.get(ctx["trend"], 0)
    o, orh, orl, orc = op["open"], op["or_high"], op["or_low"], op["or_close"]
    atr = ctx["atr_pct"] / 100 * prev["close"]
    gap = (o / prev["close"] - 1) * 100

    def add(setup, side, kind, trigger, stop, target=None, **kw):
        risk = side * (trigger - stop)
        if risk <= 0 or not p["min_risk_pct"] <= risk / trigger * 100 <= p["max_risk_pct"]:
            return False
        if target is None:
            target = trigger + side * p["target_r"] * risk
        elif side * (target - trigger) < p["min_reward_r"] * risk:
            return False
        out.append({"setup": setup, "side": side, "type": kind, "trigger": trigger,
                    "stop": stop, "target": target,
                    "target1": trigger + side * p["t1_r"] * risk, **kw})
        return True

    def or_break(setup, side, target=None):
        if (orh - orl) / o * 100 <= p["max_or_pct"]:
            add(setup, side, "stop", orh if side == 1 else orl, orl if side == 1 else orh,
                target, armed=OR_END, start=ENTRY_FROM)

    # --- breakouts and trend days, with the daily trend
    if trend:
        if ctx["nr7"] or ctx["inside"]:
            or_break("orb", trend)
        level = prev["high"] if trend == 1 else prev["low"]
        if trend * (level - o) > 0:
            add("pdh_pdl", trend, "stop", level,
                level * (1 - trend * p["pdh_stop_atr"] * ctx["atr_pct"] / 100),
                armed=dt.time(9, 15), start=ENTRY_FROM)
        if trend * gap >= p["gap_pct"] and trend * (orc - o) > 0:
            or_break("gap_go", trend)
        lv = cpr(prev["high"], prev["low"], prev["close"])
        if lv["width_pct"] < p["cpr_narrow_pct"] and (o > lv["tc"] if trend == 1
                                                      else o < lv["bc"]):
            or_break("cpr", trend)
        k = day.idx(FIRST_HOUR_END)
        if k < day.n or (day.n and day.t[-1] >= dt.time(10, 10)):
            hi, lo = day.h[:k].max(), day.lo[:k].min()
            add("first_hour", trend, "stop", hi if trend == 1 else lo, (hi + lo) / 2,
                armed=FIRST_HOUR_END, start=dt.time(10, 20))

    # --- gap fill, against the gap whatever the trend
    g = 1 if gap > 0 else -1
    if p["gap_fill_min_pct"] <= abs(gap) <= p["gap_fill_max_pct"] and g * (orc - o) < 0:
        or_break("gap_fill", -g, target=prev["close"])

    # --- patterns that complete at a bar close: the first of each per day
    done: set[str] = set()
    k0 = day.idx(OR_END)
    broke: dict[int, int] = {}
    # first bar beyond yesterday's high (1) or low (-1), if the day opened inside them
    swept = {b: int(np.argmax(x)) for b, x in ((1, day.h > prev["high"]),
                                               (-1, day.lo < prev["low"]))
             if x.any() and b * (o - prev["high" if b == 1 else "low"]) < 0}
    for i in range(k0, day.n):
        t_sig = (dt.datetime.combine(dt.date.min, day.t[i]) + dt.timedelta(minutes=BAR_MIN)
                 ).time()
        if t_sig >= LAST_ENTRY:
            break
        c, h, lo, vw = day.c[i], day.h[i], day.lo[i], day.vwap[i]
        ok = t_sig >= ENTRY_FROM

        def sig(setup, side, stop, target=None, i=i, c=c, t_sig=t_sig):
            if setup not in done and add(setup, side, "signal", c, stop, target, sig=i,
                                         sig_time=t_sig.strftime("%H:%M")):
                done.add(setup)

        if ok and trend:
            s, m = trend, p["vwap_side_bars"]
            if i >= m and (s * (day.c[i - m:i] - day.vwap[i - m:i]) > 0).all() \
                    and (lo <= vw if s == 1 else h >= vw) and s * (c - vw) > 0 \
                    and s * (c - day.o[i]) > 0:
                sig("vwap_pullback", s, (lo if s == 1 else h) - s * 0.1 * atr)
            if i > 0 and day.st_dir[i] == s and day.st_dir[i - 1] == -s and s * (c - vw) > 0:
                sig("supertrend_5m", s, day.st_line[i])
        if ok and i >= 1:
            for s in (1, -1):  # s = side of the trade; the stretch is the other way
                a = max(0, i - 2)
                ext = day.lo[a:i + 1].min() if s == 1 else day.h[a:i + 1].max()
                fresh = ext == (day.lo[:i + 1].min() if s == 1 else day.h[:i + 1].max())
                stretched = (s * (day.vwap[a:i + 1] - day.c[a:i + 1])).max() \
                    >= p["stretch_atr"] * atr
                turn = c > day.h[i - 1] if s == 1 else c < day.lo[i - 1]
                if fresh and stretched and turn:
                    sig("vwap_fade", s, ext - s * 0.05 * atr, vw)
        # failed breakout: remember the first break each way, look for a close back inside
        for b, crossed, inside in ((1, h > orh, c < orh), (-1, lo < orl, c > orl)):
            if b not in broke and crossed:
                broke[b] = i
            if b in broke and inside and i - broke[b] <= p["fail_bars"] and ok and trend != b:
                ext = day.h[broke[b]:i + 1].max() if b == 1 else day.lo[broke[b]:i + 1].min()
                sig("orb_fail", -b, ext + b * 0.05 * atr, orl if b == 1 else orh)
        for b, j in swept.items():
            level = prev["high" if b == 1 else "low"]
            if ok and j <= i <= j + p["sweep_bars"] and b * (c - level) < 0 and trend != b:
                ext = day.h[j:i + 1].max() if b == 1 else day.lo[j:i + 1].min()
                sig("liquidity_sweep", -b, ext + b * 0.05 * atr)
    return out


# ------------------------------------------------------------------ simulator
def simulate(day: Day, plan: dict, cost_pct: float, p: dict = PARAMS) -> dict[str, Any]:
    """Replay one plan on the bars so far. Conservative: a bar that touches both stop and
    target is a stop, and on the entry bar only the stop is checked. Returns `state`:
      wait     entry level not reached yet (or the entry bar has not printed)
      missed   crossed before entries open, jumped past the entry, or stopped before entry
      none     never triggered before 13:30
      open / target / stop / time   a trade, with fill, exit, ret_pct, r and pnl so far
    """
    side, trig, stop = plan["side"], plan["trigger"], plan["stop"]
    target = plan["target"]
    risk = abs(trig - stop)
    limit = p["max_chase_r"] * risk
    if plan["type"] == "stop":
        k = day.idx(plan["armed"])
        entry = None
        for i in range(k, day.n):
            if day.t[i] >= LAST_ENTRY:
                return {"state": "none"}
            if (day.h[i] if side == 1 else -day.lo[i]) >= side * trig:
                entry = i
                break
        if entry is None:
            return {"state": "wait"}
        if day.t[entry] < plan["start"]:
            return {"state": "missed", "why": "crossed before you could act",
                    "time": day.hm[entry]}
        gapped = side * (day.o[entry] - trig) > 0
        fill = day.o[entry] if gapped else trig
    else:
        entry = plan["sig"] + 2  # one full bar after the signal closes
        between = slice(plan["sig"] + 1, min(entry, day.n))
        if (side * (np.where(side == 1, day.lo[between], day.h[between]) - stop) <= 0).any():
            return {"state": "missed", "why": "hit the SL before entry",
                    "time": plan["sig_time"]}
        if entry >= day.n:
            return {"state": "wait"}
        fill = day.o[entry]
        if side * (fill - stop) <= 0:
            return {"state": "missed", "why": "hit the SL before entry", "time": day.hm[entry]}
    if side * (fill - trig) > limit:
        return {"state": "missed", "why": "jumped past the entry", "time": day.hm[entry]}

    state, px, at, t1 = "open", day.c[-1], None, None
    for i in range(entry, day.n):
        if day.t[i] >= EXIT_AT:
            state, px, at = "time", day.o[i], day.hm[i]
            break
        bad, good = (day.lo[i], day.h[i]) if side == 1 else (day.h[i], day.lo[i])
        if side * (bad - stop) <= 0:
            opened_through = i > entry and side * (day.o[i] - stop) < 0
            state, px, at = "stop", day.o[i] if opened_through else stop, day.hm[i]
            break
        if i > entry:
            if t1 is None and side * (good - plan["target1"]) >= 0:
                t1 = day.hm[i]
            if side * (good - target) >= 0:
                state, at = "target", day.hm[i]
                px = day.o[i] if side * (day.o[i] - target) > 0 else target
                break
    ret = side * (px / fill - 1) * 100 - cost_pct
    return {"state": state, "fill": float(fill), "exit": float(px), "entry_time": day.hm[entry],
            "exit_time": at, "t1_time": t1, "ret_pct": float(ret),
            "r": float(ret / 100 * fill / risk)}
