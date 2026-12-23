"""Intraday (day-trading) section: next-session plan, 9:30 morning update, 60-day backtest.

Universe: Nifty 100 (liquid enough for intraday). All trades are intraday: entries from
09:30 (after the 15-minute opening range) to 14:30, everything closed by 15:15.

Setups (direction = the stock's daily trend; flat trends are skipped):
  orb      Opening-range breakout. Watchlist: yesterday was an NR7 or inside day (range
           contraction). Trade the break of the 09:15-09:30 range; stop = other side.
  pdh_pdl  Previous-day high/low breakout. Uptrend: buy the break of yesterday's high;
           downtrend: short the break of yesterday's low. Stop 0.4x daily ATR.
  gap_go   Gap and go. Opens >= 1% beyond yesterday's close in the trend direction and the
           first 15 minutes close in that direction; trade the break of the opening range.
  cpr      Narrow-CPR day. Yesterday's central pivot range is narrow (< 0.25% of price),
           which tends to precede trending days; trade the opening-range break on the side
           the market opened (above the CPR = long, below = short).
Targets: 2R. Costs: `intraday_cost_pct` round trip (brokerage, STT, charges, slippage).

Alignment: a trade is "aligned" when the Nifty 50 and the stock's sector (average of its
Nifty 100 members) are both moving in the trade's direction at 09:30 versus yesterday's
close. The backtest reports every setup with and without that filter, so the value of
"trade with the market and the sector" is measured, not assumed.

Data: Yahoo 5-minute bars, which only go back ~60 days. That is a small sample (a few
hundred trades per setup, one market phase); treat the backtest as a sanity check.
Prices from Yahoo intraday can be delayed by a few minutes.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend import indicators as ind
from backend.core.config import AppConfig, get_config

log = logging.getLogger(__name__)

IST = "Asia/Kolkata"
OR_END = dt.time(9, 30)
LAST_ENTRY = dt.time(14, 30)
EXIT_AT = dt.time(15, 15)
NIFTY = "^NSEI"
BT_VERSION = 3
# time-of-day windows for entries; the live shortlist uses the edge of the window it is in
WINDOWS = [("09:30", "10:30"), ("10:30", "12:00"), ("12:00", "13:30"), ("13:30", "14:30")]
NO_NEW_ENTRIES = dt.time(13, 30)  # live guidance: entries after this lost money in the backtest
MIN_BT_TRADES = 30  # a setup/alignment combo needs this many backtest trades to be trusted
MIN_EDGE_R = 0.03  # ...and at least this average R after costs to make the shortlist
SETUPS = {
    "orb": {"name": "Opening-range breakout",
            "rule": "Yesterday NR7 or inside day. Break of the 09:15-09:30 range in the trend "
                    "direction; stop at the other side of the range; target 2R; out by 15:15."},
    "pdh_pdl": {"name": "Previous-day high/low breakout",
                "rule": "Uptrend: buy the break of yesterday's high. Downtrend: short the break "
                        "of yesterday's low. Stop 0.4x daily ATR; target 2R; out by 15:15."},
    "gap_go": {"name": "Gap and go",
               "rule": "Opens 1%+ beyond yesterday's close in the trend direction and the first "
                       "15 minutes close that way. Break of the opening range; stop at the other "
                       "side; target 2R; out by 15:15."},
    "cpr": {"name": "Narrow-CPR trend day",
            "rule": "Yesterday's central pivot range < 0.25% of price. Opening-range break on "
                    "the side the stock opened (above CPR = long, below = short); stop at the "
                    "other side; target 2R; out by 15:15."},
}
PARAMS = {"gap_pct": 1.0, "cpr_narrow_pct": 0.25, "max_or_pct": 2.0, "pdh_stop_atr": 0.4,
          "target_r": 2.0, "pdh_near_pct": 1.5,
          # T1 (1R) is shown as a reference level. Booking part of the position there is
          # supported (t1_pct > 0: book that % and move the stop to cost) but it earned less
          # than holding everything to T2 in the 60-day backtest, so the default is 0.
          "t1_r": 1.0, "t1_pct": 0.0}


# ------------------------------------------------------------------ data
def intraday_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/intraday")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _yahoo(sym: str) -> str:
    return sym if sym.startswith("^") else f"{sym}.NS"


def fetch_bars(symbols: list[str], period: str = "60d", interval: str = "5m",
               chunk: int = 50) -> dict[str, pd.DataFrame]:
    """5-minute bars from Yahoo (IST timestamps), one call per `chunk` symbols."""
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i: i + chunk]
        tick = [_yahoo(s) for s in part]
        for attempt in range(3):
            try:
                raw = yf.download(tick, period=period, interval=interval, group_by="ticker",
                                  auto_adjust=False, progress=False, threads=True)
                break
            except Exception as e:  # network / rate limit
                log.warning("intraday download failed (%s), retrying", e)
                time.sleep(5 * (attempt + 1))
        else:
            continue
        for s, t in zip(part, tick, strict=True):
            try:
                d = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                continue
            d = d.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
            d = d.dropna(subset=["open", "high", "low", "close"])
            if d.empty:
                continue
            idx = d.index.tz_convert(IST) if d.index.tz is not None else d.index.tz_localize(IST)
            out[s] = d.set_axis(idx)
        time.sleep(1)
    return out


def cached_bars(cfg: AppConfig, symbols: list[str], max_age_h: float = 12) -> dict:
    p = intraday_dir(cfg) / "bars_5m_60d.pkl"
    if p.exists() and time.time() - p.stat().st_mtime < max_age_h * 3600:
        bars = pd.read_pickle(p)
        if set(symbols) <= set(bars):
            return bars
    bars = fetch_bars(symbols + [NIFTY])
    pd.to_pickle(bars, p)
    return bars


def session_days(bars: pd.DataFrame) -> dict[dt.date, pd.DataFrame]:
    return {d: g for d, g in bars.groupby(bars.index.date)}


def daily_from_intraday(bars: pd.DataFrame) -> pd.DataFrame:
    g = bars.groupby(bars.index.date)
    return pd.DataFrame({"open": g.open.first(), "high": g.high.max(), "low": g.low.min(),
                         "close": g.close.last()})


# ------------------------------------------------------------------ levels & context
def cpr(h: float, lo: float, c: float) -> dict[str, float]:
    p = (h + lo + c) / 3
    bc = (h + lo) / 2
    tc = 2 * p - bc
    top, bot = max(tc, bc), min(tc, bc)
    return {"pivot": p, "tc": top, "bc": bot, "width_pct": (top - bot) / p * 100,
            "r1": 2 * p - lo, "s1": 2 * p - h}


def daily_context(df: pd.DataFrame) -> pd.DataFrame:
    """Per day (using that day's close): trend, NR7/inside flags, ATR. Ratios only, so it
    is unaffected by split adjustment."""
    c = df.close
    s20, s50 = ind.sma(c, 20), ind.sma(c, 50)
    trend = np.where((c > s20) & (s20 > s50), "up", np.where((c < s20) & (s20 < s50), "down",
                                                              "flat"))
    return pd.DataFrame({
        "trend": trend, "nr7": ind.nr7(df.high, df.low), "inside": ind.inside_bar(df.high, df.low),
        "atr_pct": ind.atr(df.high, df.low, c, 14) / c * 100,
        "above200": c > ind.sma(c, 200), "chg_pct": c.pct_change() * 100,
    }, index=df.index)


def opening(day: pd.DataFrame) -> dict[str, float] | None:
    """Opening range (09:15-09:30) and the price at 09:30."""
    t = day.index.time
    first = day[t < OR_END]
    if first.empty or (day[t >= OR_END].empty and len(first) < 3):
        return None
    return {"open": float(first.open.iloc[0]), "or_high": float(first.high.max()),
            "or_low": float(first.low.min()), "or_close": float(first.close.iloc[-1])}


def candidates_for_day(ctx: dict, op: dict, prev: dict, p=PARAMS) -> list[dict]:
    """Setups that apply to one stock on one day, given yesterday's context/levels and the
    opening range. Returns trade plans (direction, trigger, stop, target)."""
    trend = ctx["trend"]
    if trend not in ("up", "down"):
        return []
    side = 1 if trend == "up" else -1
    o, orh, orl = op["open"], op["or_high"], op["or_low"]
    or_pct = (orh - orl) / o * 100
    pdc, pdh, pdl = prev["close"], prev["high"], prev["low"]
    lv = cpr(pdh, pdl, pdc)
    gap = (o / pdc - 1) * 100
    out = []

    def orb_plan(setup):
        if or_pct > p["max_or_pct"] or orh <= orl:
            return
        trig, stop = (orh, orl) if side == 1 else (orl, orh)
        out.append({"setup": setup, "side": side, "trigger": trig, "stop": stop})

    if ctx["nr7"] or ctx["inside"]:
        orb_plan("orb")
    if side == 1 and o < pdh:
        out.append({"setup": "pdh_pdl", "side": 1, "trigger": pdh,
                    "stop": pdh * (1 - p["pdh_stop_atr"] * ctx["atr_pct"] / 100)})
    elif side == -1 and o > pdl:
        out.append({"setup": "pdh_pdl", "side": -1, "trigger": pdl,
                    "stop": pdl * (1 + p["pdh_stop_atr"] * ctx["atr_pct"] / 100)})
    if side * gap >= p["gap_pct"] and side * (op["or_close"] - o) > 0:
        orb_plan("gap_go")
    if lv["width_pct"] < p["cpr_narrow_pct"] and (
            (side == 1 and o > lv["tc"]) or (side == -1 and o < lv["bc"])):
        orb_plan("cpr")
    for t in out:
        risk = abs(t["trigger"] - t["stop"])
        t["target1"] = t["trigger"] + side * p["t1_r"] * risk
        t["target"] = t["trigger"] + side * p["target_r"] * risk  # T2
    return out


def simulate(day: pd.DataFrame, plan: dict, cost_pct: float, p=PARAMS) -> dict | None:
    """Fill and exit one intraday plan on 5-minute bars.

    Entry: buy-stop (short: sell-stop) at the trigger, filled at the trigger or at the bar's
    open if it gapped past. Exits: stop; at T1 (`t1_r` x risk) book `t1_pct`% and move the
    stop on the rest to the entry price; the rest exits at T2 (`target`), at that stop, or at
    15:15. Conservative inside a bar: on the entry bar only the stop is checked; on the bar
    that reaches T1, T2 is not checked; a stop touched on the same bar as a target wins.
    When the bars run out (live use), the rest is marked at the last close.
    """
    side, trig, stop, tgt = plan["side"], plan["trigger"], plan["stop"], plan["target"]
    risk = abs(trig - stop)
    if risk <= 0:
        return None
    t1 = plan.get("target1", trig + side * p["t1_r"] * risk)
    frac1 = p["t1_pct"] / 100
    bars = day[day.index.time >= OR_END]
    entered, fill, entry_t = False, None, None
    t1_px, t1_t = None, None  # partial booked at T1
    exit_px, reason, exit_t = None, None, None

    def touched(b, level, favourable):
        # favourable: price moved the trade's way to `level`; else against it
        up = (side == 1) == favourable
        return b.high >= level if up else b.low <= level

    for ts, b in bars.iterrows():
        t = ts.time()
        if not entered:
            if t > LAST_ENTRY:
                return None
            if touched(b, trig, True):
                fill = max(b.open, trig) if side == 1 else min(b.open, trig)
                entered, entry_t = True, t
                if touched(b, stop, False):
                    exit_px, reason, exit_t = stop, "stop", t
                    break
            continue
        if t >= EXIT_AT:
            exit_px, reason, exit_t = float(b.open), "time", t
            break
        if touched(b, stop, False):
            px = min(b.open, stop) if side == 1 else max(b.open, stop)
            exit_px, exit_t = px, t
            reason = "breakeven" if t1_px is not None else "stop"  # booked T1, rest at cost
            break
        if t1_t is None and touched(b, t1, True):
            t1_t = t  # reached T1
            if frac1 > 0:
                t1_px = max(b.open, t1) if side == 1 else min(b.open, t1)
                stop = fill  # the rest is now risk-free (before costs)
                continue
        if touched(b, tgt, True):
            exit_px, reason, exit_t = (max(b.open, tgt) if side == 1 else min(b.open, tgt)), \
                "target", t
            break
    if not entered:
        return None
    still_open = exit_px is None
    if still_open:
        exit_px, reason = float(bars.close.iloc[-1]), "time"
    def leg(px: float) -> float:
        return side * (px / fill - 1) * 100

    gross = frac1 * leg(t1_px) + (1 - frac1) * leg(exit_px) if t1_px is not None \
        else leg(exit_px)
    ret = gross - cost_pct
    return {"fill": fill, "exit": exit_px, "reason": reason, "ret_pct": ret,
            "r": ret / 100 * fill / risk, "entry_time": entry_t.strftime("%H:%M"),
            "t1_hit": t1_t is not None, "t1_booked": t1_px is not None, "t1_price": t1_px,
            "t1_time": t1_t.strftime("%H:%M") if t1_t else None,
            "exit_time": exit_t.strftime("%H:%M") if exit_t else None,
            "open": still_open}


STATUS_LABEL = {"target": "T2 hit", "stop": "stopped out", "breakeven": "T1 hit, rest at cost"}


def intraday_status(day: pd.DataFrame, plan: dict, cost_pct: float
                    ) -> tuple[str, dict | None]:
    """Where a plan stands now, replaying today's bars with the backtest's rules:
    waiting / no entry (past 14:30) / open / open, past T1 / T2 hit / stopped out /
    T1 hit, rest at cost (only when booking at T1) / closed (15:15)."""
    res = simulate(day, plan, cost_pct)
    last_t = day.index[-1].time()
    if res is None:
        return ("no entry" if last_t > LAST_ENTRY else "waiting"), None
    if res["reason"] in STATUS_LABEL:
        return STATUS_LABEL[res["reason"]], res
    if res["open"] and last_t < EXIT_AT:  # ran out of bars, not the 15:15 exit
        return ("open, past T1" if res["t1_hit"] else "open"), res
    return "closed", res


def opening_moves(days_by_sym: dict, prev_close: dict, day: dt.date) -> dict[str, float]:
    """Each symbol's 09:30 price vs yesterday's close, in %."""
    out = {}
    for s, days in days_by_sym.items():
        d = days.get(day)
        pc = prev_close.get(s, {}).get(day)
        if d is None or pc is None:
            continue
        op = opening(d)
        if op:
            out[s] = (op["or_close"] / pc - 1) * 100
    return out


# ------------------------------------------------------------------ backtest
def window_of(t: dt.time | str) -> str | None:
    """Label of the entry window containing time `t` ("09:30-10:30" ...), None outside."""
    hhmm = t if isinstance(t, str) else t.strftime("%H:%M")
    for a, b in WINDOWS:
        if a <= hhmm < b:
            return f"{a}-{b}"
    return None


def stats(rows: list[dict]) -> dict[str, Any]:
    if not rows:
        return {"trades": 0}
    r = np.array([x["r"] for x in rows])
    ret = np.array([x["ret_pct"] for x in rows])
    gains, losses = ret[ret > 0].sum(), -ret[ret < 0].sum()
    return {"trades": len(rows), "win_rate": round(float((ret > 0).mean() * 100), 1),
            "avg_r": round(float(r.mean()), 3), "avg_ret_pct": round(float(ret.mean()), 3),
            "profit_factor": round(float(gains / losses), 2) if losses > 0 else None,
            "target_rate": round(float(np.mean([x["reason"] == "target" for x in rows]) * 100),
                                 1),
            "t1_rate": round(float(np.mean([bool(x.get("t1_hit")) for x in rows]) * 100), 1),
            "worst_r": round(float(r.min()), 2), "best_r": round(float(r.max()), 2)}


def backtest(bars: dict[str, pd.DataFrame], daily: dict[str, pd.DataFrame],
             sector_of: dict[str, str], cost_pct: float) -> dict[str, Any]:
    days_by_sym = {s: session_days(b) for s, b in bars.items()}
    prev_close: dict[str, dict] = {}
    prev_bar: dict[str, dict] = {}
    for s, b in bars.items():
        dd = daily_from_intraday(b)
        prev_close[s] = dict(zip(dd.index[1:], dd.close.shift(1).iloc[1:], strict=True))
        prev_bar[s] = {d: {"high": h, "low": lo, "close": c} for d, h, lo, c in zip(
            dd.index[1:], dd.high.shift(1).iloc[1:], dd.low.shift(1).iloc[1:],
            dd.close.shift(1).iloc[1:], strict=True)}
    ctx_by = {s: daily_context(d) for s, d in daily.items() if len(d) >= 60}
    trades: list[dict] = []
    all_days = sorted({d for s in days_by_sym for d in days_by_sym[s]})
    for day in all_days[1:]:
        moves = opening_moves(days_by_sym, prev_close, day)
        nifty = moves.get(NIFTY)
        sec_moves: dict[str, list] = {}
        for s, m in moves.items():
            if s != NIFTY:
                sec_moves.setdefault(sector_of.get(s, "Other"), []).append(m)
        sec_avg = {k: float(np.mean(v)) for k, v in sec_moves.items()}
        for s, days in days_by_sym.items():
            if s == NIFTY or s not in ctx_by or day not in days or day not in prev_bar[s]:
                continue
            c = ctx_by[s]
            prior = c.index[c.index.date < day]
            if len(prior) == 0:
                continue
            cx = c.loc[prior[-1]].to_dict()
            op = opening(days[day])
            if op is None:
                continue
            pb = prev_bar[s][day]
            if abs(op["open"] / pb["close"] - 1) > 0.2:  # split / bad data
                continue
            for plan in candidates_for_day(cx, op, pb):
                res = simulate(days[day], plan, cost_pct)
                if res is None:
                    continue
                sm = sec_avg.get(sector_of.get(s, "Other"))
                aligned = (nifty is not None and sm is not None
                           and plan["side"] * nifty > 0 and plan["side"] * sm > 0)
                trades.append({"symbol": s, "date": str(day), "setup": plan["setup"],
                               "side": plan["side"], "aligned": aligned, **res})
    out: dict[str, Any] = {"days": len(all_days) - 1,
                           "start": str(all_days[1]) if len(all_days) > 1 else None,
                           "end": str(all_days[-1]) if all_days else None,
                           "cost_pct": cost_pct, "setups": {}}
    for k in SETUPS:
        t = [x for x in trades if x["setup"] == k]
        out["setups"][k] = {
            "all": stats(t), "aligned": stats([x for x in t if x["aligned"]]),
            "not_aligned": stats([x for x in t if not x["aligned"]]),
            "long": stats([x for x in t if x["side"] == 1]),
            "short": stats([x for x in t if x["side"] == -1]),
        }
    out["all"] = {"all": stats(trades), "aligned": stats([x for x in trades if x["aligned"]]),
                  "not_aligned": stats([x for x in trades if not x["aligned"]])}
    labels = [f"{a}-{b}" for a, b in WINDOWS]
    for x in trades:
        x["window"] = window_of(x["entry_time"])

    def by_window(rows: list[dict]) -> dict[str, dict]:
        return {al: {w: stats([x for x in rows if x["aligned"] == (al == "aligned")
                               and x["window"] == w]) for w in labels}
                for al in ("aligned", "not_aligned")}

    out["windows"] = labels
    out["by_window"] = {"all": by_window(trades),
                        **{k: by_window([x for x in trades if x["setup"] == k]) for k in SETUPS}}
    return out


def edge_for(bt: dict | None, setup: str, aligned: bool, window: str | None
             ) -> tuple[float | None, dict, str]:
    """Backtest edge for a live trade entered now: the setup's own record in this time window
    if it has enough trades, else all setups pooled in this window. Returns (avg R or None,
    stats, basis)."""
    if not bt or window is None or "by_window" not in bt:
        return None, {}, "none"
    al = "aligned" if aligned else "not_aligned"
    own = bt["by_window"].get(setup, {}).get(al, {}).get(window, {})
    if own.get("trades", 0) >= MIN_BT_TRADES:
        return own.get("avg_r"), own, "setup"
    pooled = bt["by_window"]["all"][al].get(window, {})
    if pooled.get("trades", 0) >= MIN_BT_TRADES:
        return pooled.get("avg_r"), pooled, "all setups"
    return None, own or pooled, "too few trades"


def phase_of(t: dt.time) -> str:
    """Where the session is: opening (before 09:30), entries, manage (no new entries),
    closed (after the 15:15 exit)."""
    if t < OR_END:
        return "opening"
    if t < NO_NEW_ENTRIES:
        return "entries"
    if t < EXIT_AT:
        return "manage"
    return "closed"


# ------------------------------------------------------------------ plan (evening) + morning
def _load_daily(store, symbols):
    return {s: d for s, d in store.load_many(symbols).items() if len(d) >= 60}


def market_context(bench: pd.DataFrame) -> dict[str, Any]:
    c = bench.close
    x = float(c.iloc[-1])
    s20, s50, s200 = (float(ind.sma(c, n).iloc[-1]) for n in (20, 50, 200))
    score = sum([x > s20, x > s50, x > s200, s20 > s50])
    return {"date": str(bench.index[-1].date()), "close": round(x, 2),
            "chg_pct": round((x / float(c.iloc[-2]) - 1) * 100, 2),
            "chg_5d_pct": round((x / float(c.iloc[-6]) - 1) * 100, 2),
            "vs_sma20": round((x / s20 - 1) * 100, 2), "vs_sma50": round((x / s50 - 1) * 100, 2),
            "vs_sma200": round((x / s200 - 1) * 100, 2),
            "bias": "bullish" if score >= 3 else "bearish" if score <= 1 else "mixed",
            "score": score}


def build_plan(store, cfg: AppConfig, sectors: list[dict] | None = None,
               rows: list[dict] | None = None) -> dict[str, Any]:
    """Next-session watchlist from daily data up to the last close."""
    from backend.data.universe import load_universe

    members = load_universe(cfg.path(cfg.data.universes_dir), "nifty100")
    syms = [m.symbol for m in members]
    sector_of = {m.symbol: m.industry or "Other" for m in members}
    daily = _load_daily(store, syms)
    bench = store.load(cfg.data.index_symbol)
    sec_by = {s["sec"]: s for s in (sectors or [])}
    row_by = {r["s"]: r for r in (rows or [])}
    watch = []
    for s, df in daily.items():
        c = daily_context(df)
        x = c.iloc[-1]
        last = df.iloc[-1]
        lv = cpr(float(last.high), float(last.low), float(last.close))
        sec = sector_of.get(s, "Other")
        sinfo = sec_by.get(sec, {})
        setups = []
        if x.trend in ("up", "down"):
            setups.append("gap_go")  # decided at the open
            if x.nr7 or x.inside:
                setups.append("orb")
            near = (float(last.high) / float(last.close) - 1) * 100 if x.trend == "up" else \
                (float(last.close) / float(last.low) - 1) * 100
            if near <= PARAMS["pdh_near_pct"]:
                setups.append("pdh_pdl")
            if lv["width_pct"] < PARAMS["cpr_narrow_pct"]:
                setups.append("cpr")
        if setups == ["gap_go"] or not setups:
            continue
        side = 1 if x.trend == "up" else -1
        sec_rank, sec_of_n = sinfo.get("rank"), sinfo.get("of")
        sec_ok = None if sec_rank is None or not sec_of_n else (
            sec_rank <= sec_of_n / 2 if side == 1 else sec_rank > sec_of_n / 2)
        pre = None  # previous-day breakout levels are known before the open
        if "pdh_pdl" in setups:
            e = float(last.high) if side == 1 else float(last.low)
            st = e * (1 - side * PARAMS["pdh_stop_atr"] * float(x.atr_pct) / 100)
            rk = abs(e - st)
            pre = {"setup": "pdh_pdl", "entry": round(e, 2), "stop": round(st, 2),
                   "target1": round(e + side * PARAMS["t1_r"] * rk, 2),
                   "target2": round(e + side * PARAMS["target_r"] * rk, 2),
                   "risk_pct": round(rk / e * 100, 2)}
        watch.append({
            "symbol": s, "name": next((m.name for m in members if m.symbol == s), None),
            "preopen": pre,
            "sector": sec, "sector_rank": sec_rank, "sector_of": sec_of_n,
            "sector_supports": sec_ok, "side": side, "trend": x.trend,
            "setups": [k for k in setups if k != "gap_go"] + ["gap_go"],
            "nr7": bool(x.nr7), "inside": bool(x.inside),
            "atr_pct": round(float(x.atr_pct), 2), "rs6": row_by.get(s, {}).get("rs6"),
            "levels": {"pdh": round(float(last.high), 2), "pdl": round(float(last.low), 2),
                       "pdc": round(float(last.close), 2),
                       **{k: round(v, 2) for k, v in lv.items()}},
        })
    mkt = market_context(bench)
    watch.sort(key=lambda w: (-(w["sector_supports"] is True),
                              -(w["side"] == (1 if mkt["bias"] == "bullish" else -1)),
                              -len(w["setups"]), w["symbol"]))
    return {"plan_for": "next session after " + mkt["date"], "based_on": mkt["date"],
            "market": mkt, "watchlist": watch, "universe": "nifty100",
            "sector_of": sector_of,
            "pdc_all": {s: round(float(d.close.iloc[-1]), 2) for s, d in daily.items()}}


def morning_update(plan: dict, bars_today: dict[str, pd.DataFrame], bt: dict | None,
                   cost_pct: float) -> dict[str, Any] | None:
    """After 09:30: opening range, gaps, Nifty and sector opening moves, ranked shortlist."""
    nb = bars_today.get(NIFTY)
    if nb is None or nb.empty:
        return None
    today = nb.index[-1].date()
    nd = nb[nb.index.date == today]
    nop = opening(nd)
    if nop is None:
        return None
    # the last bar is labelled with its start; data runs to 5 minutes later
    now_dt = (nd.index[-1] + pd.Timedelta(minutes=5)).tz_localize(None).to_pydatetime()
    phase = phase_of(now_dt.time())
    window_now = window_of(now_dt.time())
    nifty_days = daily_from_intraday(nb)
    nifty_prev = nifty_days.close[nifty_days.index < today]
    pdc_n = float(nifty_prev.iloc[-1]) if len(nifty_prev) else plan["market"]["close"]
    nifty_move = (float(nd.close.iloc[-1]) / pdc_n - 1) * 100
    nifty_930 = (nop["or_close"] / pdc_n - 1) * 100
    sector_of = plan["sector_of"]
    w_by = {w["symbol"]: w for w in plan["watchlist"]}
    moves, sec_moves = {}, {}
    prev_by: dict[str, dict] = {}
    for s, b in bars_today.items():
        dd = daily_from_intraday(b)
        before = dd[dd.index < today]
        if len(before):
            r = before.iloc[-1]
            prev_by[s] = {"high": float(r.high), "low": float(r.low), "close": float(r.close)}
    for s, b in bars_today.items():
        if s == NIFTY:
            continue
        d = b[b.index.date == today]
        op = opening(d) if not d.empty else None
        pc = (prev_by.get(s) or {}).get("close") or (plan.get("pdc_all") or {}).get(s)
        if op is None or not pc:
            continue
        m = (op["or_close"] / pc - 1) * 100
        moves[s] = (op, m, d)
        sec_moves.setdefault(sector_of.get(s, "Other"), []).append(m)
    sectors = sorted(({"sector": k, "move_930_pct": round(float(np.mean(v)), 2), "n": len(v)}
                      for k, v in sec_moves.items()), key=lambda x: -x["move_930_pct"])
    sec_avg = {x["sector"]: x["move_930_pct"] for x in sectors}
    picks = []
    for s, (op, _m, d) in moves.items():
        w = w_by.get(s)
        if w is None:
            continue
        prev = prev_by.get(s) or {"high": w["levels"]["pdh"], "low": w["levels"]["pdl"],
                                  "close": w["levels"]["pdc"]}
        cx = {"trend": w["trend"], "nr7": w["nr7"], "inside": w["inside"],
              "atr_pct": w["atr_pct"]}
        last = float(d.close.iloc[-1])
        sm = sec_avg.get(w["sector"])
        plans = []
        for plan_t in candidates_for_day(cx, op, prev):
            side = plan_t["side"]
            aligned = side * nifty_930 > 0 and sm is not None and side * sm > 0
            st = ((bt or {}).get("setups", {}).get(plan_t["setup"], {})
                  .get("aligned" if aligned else "not_aligned", {}))
            edge = st.get("avg_r") if st.get("trades", 0) >= MIN_BT_TRADES else None
            plans.append((plan_t, aligned, st, edge))
        if not plans:
            continue
        # one row per stock. If a setup already triggered, that is the trade; otherwise
        # the waiting setup with the best edge for *this* time of day. Every agreeing setup
        # is listed (confluence).
        rows = []
        for plan_t, aligned, _st, _edge in plans:
            status, res = intraday_status(d, plan_t, cost_pct)
            entered_t = res["entry_time"] if res else None
            win = window_of(entered_t) if entered_t else window_now
            edge, st, basis = edge_for(bt, plan_t["setup"], aligned, win)
            rows.append((plan_t, aligned, status, res, entered_t, win, edge, st, basis))
        trig_rows = [r for r in rows if r[3] is not None]
        if trig_rows:
            # the first setup to trigger; ties (same bar) go to the better edge
            pick = min(trig_rows, key=lambda r: (r[4] or "99", -(r[6] if r[6] is not None
                                                                 else -9)))
        else:
            pick = max(rows, key=lambda r: (r[6] is not None, r[6] or -9))
        plan_t, aligned, status, res, entered_t, win, edge, st, basis = pick
        fill = round(float(res["fill"]), 2) if res else None
        exit_px = None if (res is None or res["open"]) else round(float(res["exit"]), 2)
        side = plan_t["side"]
        agree = sorted({r[0]["setup"] for r in rows})
        risk = abs(plan_t["trigger"] - plan_t["stop"])
        pnl_r = round(float(res["r"]), 2) if res else None  # marked to the last price if open
        score = (2 if aligned else 0) + (1 if w["sector_supports"] else 0) \
            + (edge or 0) * 10 + 0.5 * (len(agree) - 1)
        to_trigger = (plan_t["trigger"] / last - 1) * 100 * side
        late = entered_t is not None and entered_t >= NO_NEW_ENTRIES.strftime("%H:%M")
        picks.append({
            "symbol": s, "name": w["name"], "sector": w["sector"],
            "setup": plan_t["setup"], "setup_name": SETUPS[plan_t["setup"]]["name"],
            "setups": agree, "side": "long" if side == 1 else "short",
            "trigger": round(plan_t["trigger"], 2), "stop": round(plan_t["stop"], 2),
            "target": round(plan_t["target"], 2), "target1": round(plan_t["target1"], 2),
            "risk_pct": round(risk / plan_t["trigger"] * 100, 2),
            "t1_hit": bool(res and res["t1_hit"]), "t1_time": res["t1_time"] if res else None,
            "exit_time": res["exit_time"] if res else None,
            "last": round(last, 2), "to_trigger_pct": round(to_trigger, 2),
            "gap_pct": round((op["open"] / prev["close"] - 1) * 100, 2),
            "or_high": round(op["or_high"], 2), "or_low": round(op["or_low"], 2),
            "aligned": aligned, "sector_move_pct": sm, "sector_supports": w["sector_supports"],
            "status": status, "fill": fill, "exit": exit_px, "entry_time": entered_t,
            "pnl_r": pnl_r, "window": win,
            "after_cutoff": late, "backtest": st or None, "edge_basis": basis,
            "edge_ok": edge is not None and edge >= MIN_EDGE_R, "score": round(score, 2),
        })
    picks.sort(key=lambda x: -x["score"])
    waiting = [x for x in picks if x["status"] == "waiting"]
    live = phase == "entries"
    short = [x for x in waiting if x["edge_ok"]] if live else []
    others = [x for x in waiting if not x["edge_ok"]] if live else []
    live_first = {"open": 0, "open, past T1": 0}
    triggered = sorted((x for x in picks if x["fill"] is not None),
                       key=lambda x: (live_first.get(x["status"], 1), x["entry_time"] or ""))

    prev_session = str(max((d for d in daily_from_intraday(nb).index if d < today),
                           default=plan["based_on"]))

    def mins(t: dt.time) -> int:
        """Minutes from the data time to `t` today (0 once passed)."""
        return max(0, int((dt.datetime.combine(today, t) - now_dt).total_seconds() // 60))

    return {"date": str(today), "as_of": nd.index[-1].strftime("%H:%M IST"),
            "phase": phase, "window": window_now,
            "minutes_to_cutoff": mins(NO_NEW_ENTRIES), "minutes_to_exit": mins(EXIT_AT),
            "no_new_entries_after": NO_NEW_ENTRIES.strftime("%H:%M"),
            "nifty": {"open": round(nop["open"], 2), "gap_pct": round((nop["open"] / pdc_n - 1)
                                                                      * 100, 2),
                      "move_930_pct": round(nifty_930, 2), "move_now_pct": round(nifty_move, 2),
                      "or_high": round(nop["or_high"], 2), "or_low": round(nop["or_low"], 2),
                      "direction": "up" if nifty_930 > 0 else "down"},
            "sectors": sectors, "shortlist": short[:15], "others": others[:20],
            "triggered": triggered, "candidates": len(picks), "cost_pct": cost_pct,
            "prev_session": prev_session,
            # the daily data behind the watchlist (trend, NR7) should be from prev_session
            "plan_stale": plan["based_on"] < prev_session}


# ------------------------------------------------------------------ orchestration
def snapshot_path(cfg: AppConfig) -> Path:
    return cfg.path("data/snapshot") / "intraday.json"


def run(mode: str = "plan", cfg: AppConfig | None = None, backtest_bars: bool = True) -> dict:
    """mode 'plan' (evening): watchlist + weekly 60-day backtest.
    mode 'morning' (after 09:30 IST): plan + today's opening data and shortlist."""
    from backend.core.db import get_engine
    from backend.data.store import PriceStore

    cfg = cfg or get_config()
    store = PriceStore(get_engine())
    snap = cfg.path("data/snapshot")
    def _read(name: str, default):
        f = snap / name
        return json.loads(f.read_text()) if f.exists() else default

    summary = _read("summary.json", {})
    rows = _read("stocks.json", {}).get("rows", [])
    plan = build_plan(store, cfg, summary.get("sectors"), rows)
    cost = cfg.backtest.intraday_cost_pct
    syms = sorted(plan["sector_of"])
    bt_path = intraday_dir(cfg) / "backtest.json"
    week = dt.date.today().isocalendar()[:2]
    bt = None
    if bt_path.exists():
        old = json.loads(bt_path.read_text())
        if old.get("week") == list(week) and old.get("version") == BT_VERSION \
                and old.get("cost_pct") == cost:
            bt = old
    if bt is None and backtest_bars:
        try:
            bars = cached_bars(cfg, syms)
            daily = _load_daily(store, syms)
            bt = backtest(bars, daily, plan["sector_of"], cost)
            bt.update({"week": list(week), "version": BT_VERSION})
            bt_path.write_text(json.dumps(bt, default=str))
        except Exception:
            log.exception("intraday backtest failed")
    morning = None
    if mode == "morning":
        today_bars = fetch_bars(syms + [NIFTY], period="5d", interval="5m")
        morning = morning_update(plan, today_bars, bt, cost)
        if morning is None:
            log.info("intraday: no 09:30 data for today yet (holiday, weekend or too early)")
    out = {"built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"), "mode": mode,
           **{k: v for k, v in plan.items() if k not in ("sector_of", "pdc_all")},
           "morning": morning, "backtest": bt, "setups": SETUPS, "params": PARAMS,
           "method": __doc__}
    p = snapshot_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, default=str))
    return out


def auto_mode(now: dt.datetime | None = None) -> str:
    """'morning' on a weekday between 09:30 and 15:30 IST, else 'plan'."""
    from zoneinfo import ZoneInfo

    now = now or dt.datetime.now(ZoneInfo(IST))
    if now.weekday() < 5 and dt.time(9, 30) <= now.time() <= dt.time(15, 30):
        return "morning"
    return "plan"


def main() -> None:
    import argparse

    from backend.core.logging import setup_logging

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", choices=["plan", "morning", "auto"], nargs="?", default="auto",
                    help="auto = morning during market hours (IST), else plan")
    a = ap.parse_args()
    setup_logging()
    out = run(auto_mode() if a.mode == "auto" else a.mode)
    m = out.get("morning")
    print(json.dumps({"watchlist": len(out["watchlist"]), "market": out["market"]["bias"],
                      "morning": None if not m else {"date": m["date"],
                                                      "shortlist": len(m["shortlist"])}}))


if __name__ == "__main__":
    main()
