"""Day-trading section: today's ideas, the next-session watchlist and the 60-day backtest.

Universe: Nifty 100 (liquid enough for intraday). The setups, their shared rules (entries
09:45-13:30, no chasing, out by 15:15) and the simulator are in `intraday_setups.py`; the
live page and the backtest run exactly the same code.

With the market: a trade is "aligned" when the Nifty 50 and the stock's sector (average of
its Nifty 100 members) are both on the trade's side of yesterday's close just before entry.
The backtest reports each setup with and against the market, so the value of that filter is
measured, not assumed.

Verdicts: a setup only counts as "promising" if it made money after costs in both halves of
the test period and on the average day. Trades on one day move together, so many trades on a
few days is weak evidence. With eleven setups tested, one or two will look good by luck.

Data: Yahoo 5-minute bars, which only go back about 60 days and can be a few minutes late.
Costs: `intraday_cost_pct` round trip (brokerage, STT, charges, slippage).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from backend import alerts
from backend import indicators as ind
from backend.core.config import AppConfig, get_config
from backend.intraday_setups import (
    BAR_MIN,
    ENTRY_FROM,
    EXIT_AT,
    LAST_ENTRY,
    PARAMS,
    SEGMENTS,
    SETUPS,
    Day,
    cpr,
    opening,
    plans_for_day,
    simulate,
    split_days,
)
from backend.strategies.runner import latest_session

log = logging.getLogger(__name__)

IST = "Asia/Kolkata"
NIFTY = "^NSEI"
BT_VERSION = 5
WINDOWS = [("09:45", "10:30"), ("10:30", "12:00"), ("12:00", "13:30")]
MIN_TRADES = 30  # fewer trades than this (or than MIN_DAYS days) is "too few to judge"
MIN_DAYS = 15
MIN_EDGE_R = 0.03
MAX_GAP = 0.2  # a bigger overnight change is a split, bonus or bad data
FRESH_MIN = 10  # an entry this recent, with price still close to it, can still be taken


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


def daily_from_intraday(bars: pd.DataFrame) -> pd.DataFrame:
    g = bars.groupby(bars.index.date)
    return pd.DataFrame({"open": g.open.first(), "high": g.high.max(), "low": g.low.min(),
                         "close": g.close.last()})


# ------------------------------------------------------------------ context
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


class Moves:
    """% move versus yesterday's close, per 5-minute bar, for the Nifty and each sector."""

    def __init__(self, bars: dict[str, pd.DataFrame], sector_of: dict[str, str]):
        close = pd.DataFrame({s: b.close for s, b in bars.items()}).sort_index()
        dates = pd.Index(close.index.date)
        last = close.groupby(dates).last()
        prev = last.shift(1).reindex(dates).set_axis(close.index)
        mv = (close.groupby(dates).ffill() / prev - 1) * 100
        # a split or bonus today is not a move: one unadjusted stock would drag its sector
        first = pd.DataFrame({s: b.open for s, b in bars.items()}).sort_index() \
            .groupby(dates).transform("first")
        mv = mv.where((first / prev - 1).abs() <= MAX_GAP)
        self.nifty = mv[NIFTY] if NIFTY in mv else pd.Series(np.nan, index=mv.index)
        stocks = mv.drop(columns=[NIFTY], errors="ignore")
        names = pd.Series({s: sector_of.get(s, "Other") for s in stocks.columns})
        self.sector = stocks.T.groupby(names).mean().T
        self._nifty = self.nifty.to_dict()
        self._sector = self.sector.to_dict()

    def at(self, sector: str, ts: pd.Timestamp) -> tuple[float | None, float | None]:
        """(nifty, sector) moves at the close of the bar starting at `ts`."""
        n, s = self._nifty.get(ts), self._sector.get(sector, {}).get(ts)
        return (None if n is None or n != n else float(n),
                None if s is None or s != s else float(s))


def is_aligned(side: int, nifty: float | None, sector: float | None) -> bool:
    return nifty is not None and sector is not None and side * nifty > 0 and side * sector > 0


# ------------------------------------------------------------------ backtest
def window_of(hhmm: str) -> str | None:
    return next((f"{a}-{b}" for a, b in WINDOWS if a <= hhmm < b), None)


def stats(rows: list[dict], split: str | None = None) -> dict[str, Any]:
    """Summary of simulated trades. `split` is the first date of the second half."""
    if not rows:
        return {"trades": 0, "days": 0, "verdict": "few"}
    r = np.array([x["r"] for x in rows])
    ret = np.array([x["ret_pct"] for x in rows])
    gains, losses = ret[ret > 0].sum(), -ret[ret < 0].sum()
    by_day: dict[str, list] = {}
    for x in rows:
        by_day.setdefault(x["date"], []).append(x["r"])
    day_avg = np.array([np.mean(v) for v in by_day.values()])
    out: dict[str, Any] = {
        "trades": len(rows), "days": len(by_day),
        "win_rate": round(float((ret > 0).mean() * 100), 1),
        "avg_r": round(float(r.mean()), 3), "avg_ret_pct": round(float(ret.mean()), 3),
        "day_avg_r": round(float(day_avg.mean()), 3),
        "profit_factor": round(float(gains / losses), 2) if losses > 0 else None,
        "target_rate": round(float(np.mean([x["state"] == "target" for x in rows]) * 100), 1),
        "worst_r": round(float(r.min()), 2)}
    if split:
        a = [x["r"] for x in rows if x["date"] < split]
        b = [x["r"] for x in rows if x["date"] >= split]
        out["first_half_r"] = round(float(np.mean(a)), 3) if a else None
        out["second_half_r"] = round(float(np.mean(b)), 3) if b else None
    out["verdict"] = verdict(out)
    return out


def verdict(s: dict) -> str:
    """few | losing | mixed | promising. Never "proven": 60 days cannot prove anything."""
    if s.get("trades", 0) < MIN_TRADES or s.get("days", 0) < MIN_DAYS:
        return "few"
    if s["avg_r"] <= 0:
        return "losing"
    halves = (s.get("first_half_r"), s.get("second_half_r"))
    if s["avg_r"] >= MIN_EDGE_R and s["day_avg_r"] > 0 and all(h is not None and h > 0
                                                               for h in halves):
        return "promising"
    return "mixed"


def backtest_trades(bars: dict[str, pd.DataFrame], daily: dict[str, pd.DataFrame],
                    sector_of: dict[str, str], cost_pct: float) -> list[dict]:
    moves = Moves(bars, sector_of)
    trades: list[dict] = []
    for s, b in bars.items():
        if s == NIFTY or s not in daily or len(daily[s]) < 60:
            continue
        ctx = daily_context(daily[s])
        ctx_days = np.array(ctx.index.date)
        dd = daily_from_intraday(b)
        days = split_days(b)
        sec = sector_of.get(s, "Other")
        for j in range(1, len(dd)):
            d = dd.index[j]
            k = int(np.searchsorted(ctx_days, d)) - 1
            if k < 0:
                continue
            prev = dd.iloc[j - 1][["high", "low", "close"]].to_dict()
            day: Day = days[d]
            if abs(day.o[0] / prev["close"] - 1) > MAX_GAP:
                continue
            for plan in plans_for_day(ctx.iloc[k].to_dict(), prev, day):
                res = simulate(day, plan, cost_pct)
                if "r" not in res:
                    continue
                ts = pd.Timestamp(f"{d} {res['entry_time']}", tz=IST)
                n, sm = moves.at(sec, ts - pd.Timedelta(minutes=BAR_MIN))
                trades.append({"symbol": s, "date": str(d), "setup": plan["setup"],
                               "side": plan["side"],
                               "aligned": is_aligned(plan["side"], n, sm),
                               "window": window_of(res["entry_time"]), **res})
    return trades


def drop_unfinished(bars: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Without the last session if it is still running: its trades have no result yet."""
    last = max(b.index[-1] for b in bars.values())
    if last.time() >= EXIT_AT:
        return bars
    out = {s: b[b.index.date < last.date()] for s, b in bars.items()}
    return {s: b for s, b in out.items() if len(b)}


def backtest(bars: dict[str, pd.DataFrame], daily: dict[str, pd.DataFrame],
             sector_of: dict[str, str], cost_pct: float) -> dict[str, Any]:
    bars = drop_unfinished(bars)
    trades = backtest_trades(bars, daily, sector_of, cost_pct)
    all_days = sorted({str(d) for b in bars.values() for d in set(b.index.date)})[1:]
    split = all_days[len(all_days) // 2] if all_days else None

    def group(rows: list[dict]) -> dict[str, Any]:
        al = [x for x in rows if x["aligned"]]
        no = [x for x in rows if not x["aligned"]]
        return {"all": stats(rows, split), "aligned": stats(al, split),
                "not_aligned": stats(no, split),
                "long": stats([x for x in rows if x["side"] == 1], split),
                "short": stats([x for x in rows if x["side"] == -1], split),
                "windows": {f"{a}-{b}": stats([x for x in al if x["window"] == f"{a}-{b}"],
                                              split) for a, b in WINDOWS}}

    return {"days": len(all_days), "start": all_days[0] if all_days else None,
            "end": all_days[-1] if all_days else None, "split": split, "cost_pct": cost_pct,
            "windows": [f"{a}-{b}" for a, b in WINDOWS], "total": group(trades),
            "setups": {k: group([x for x in trades if x["setup"] == k]) for k in SETUPS}}


def evidence(bt: dict | None, setup: str, aligned: bool) -> dict[str, Any]:
    """The setup's own backtest record in the same market condition."""
    if not bt:
        return {"trades": 0, "days": 0, "verdict": "few"}
    return bt["setups"][setup]["aligned" if aligned else "not_aligned"]


# ------------------------------------------------------------------ next-session plan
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


def build_plan(store, cfg: AppConfig, sectors: list[dict] | None = None) -> dict[str, Any]:
    """Daily context of every Nifty 100 stock, and the next-session watchlist."""
    from backend.data.universe import load_universe

    members = load_universe(cfg.path(cfg.data.universes_dir), "nifty100")
    sector_of = {m.symbol: m.industry or "Other" for m in members}
    daily = _load_daily(store, [m.symbol for m in members])
    bench = store.load(cfg.data.index_symbol)
    ranks = {s["sec"]: s for s in (sectors or [])}
    mkt = market_context(bench)
    ctx_all, watch = {}, []
    for m in members:
        df = daily.get(m.symbol)
        if df is None:
            continue
        x = daily_context(df).iloc[-1]
        last = df.iloc[-1]
        prev = {"high": float(last.high), "low": float(last.low), "close": float(last.close)}
        ctx_all[m.symbol] = {"trend": x.trend, "nr7": bool(x.nr7), "inside": bool(x.inside),
                             "atr_pct": float(x.atr_pct), "prev": prev,
                             "date": str(df.index[-1].date())}
        side = {"up": 1, "down": -1}.get(x.trend)
        if side is None:
            continue
        lv = cpr(prev["high"], prev["low"], prev["close"])
        level = prev["high"] if side == 1 else prev["low"]
        setups = [k for k, ok in (
            ("orb", x.nr7 or x.inside),
            ("pdh_pdl", abs(level / prev["close"] - 1) * 100 <= PARAMS["pdh_near_pct"]),
            ("cpr", lv["width_pct"] < PARAMS["cpr_narrow_pct"])) if ok]
        if not setups:
            continue
        sec = ranks.get(sector_of[m.symbol], {})
        rank, of = sec.get("rank"), sec.get("of")
        pre = None
        if "pdh_pdl" in setups:  # the only levels known before the open
            risk = level * PARAMS["pdh_stop_atr"] * float(x.atr_pct) / 100
            if PARAMS["min_risk_pct"] <= risk / level * 100 <= PARAMS["max_risk_pct"]:
                pre = {"setup": "pdh_pdl", "entry": round(level, 2),
                       "stop": round(level - side * risk, 2),
                       "target1": round(level + side * PARAMS["t1_r"] * risk, 2),
                       "target": round(level + side * PARAMS["target_r"] * risk, 2)}
        watch.append({
            "symbol": m.symbol, "name": m.name, "sector": sector_of[m.symbol],
            "sector_rank": rank, "sector_of": of,
            "sector_supports": None if not rank or not of else (rank <= of / 2) == (side == 1),
            "side": "long" if side == 1 else "short", "setups": setups, "preopen": pre})
    good = "long" if mkt["bias"] == "bullish" else "short" if mkt["bias"] == "bearish" else None
    watch.sort(key=lambda w: (w["sector_supports"] is not True, w["side"] != good,
                              -len(w["setups"]), w["symbol"]))
    # judged by the stocks: Yahoo sometimes misses a day of the index only
    session = latest_session(daily)
    return {"based_on": str(session.date()) if session is not None else mkt["date"],
            "market": mkt, "watchlist": watch, "universe": "nifty100", "sector_of": sector_of,
            "names": {m.symbol: m.name for m in members},
            "ctx_all": ctx_all}


# ------------------------------------------------------------------ live update
def phase_of(t: dt.time) -> str:
    """before 09:45 "opening", then "entries", from 13:30 "manage", from 15:15 "closed"."""
    return ("opening" if t < ENTRY_FROM else "entries" if t < LAST_ENTRY
            else "manage" if t < EXIT_AT else "closed")


def _mins(a: str, b: dt.datetime) -> float:
    h, m = map(int, a.split(":"))
    return b.hour * 60 + b.minute - (h * 60 + m)


def live_state(res: dict, plan: dict, last: float, now: dt.datetime) -> str:
    """The page's state for a plan:
      enter    act now: a pattern just completed, or an entry just hit, with price still near
      wait     level not reached yet
      active   entered earlier; too late to join, shown to follow it
      late     missed: crossed too early, jumped past, or stopped before entry
      target / stopped / closed   finished trades
      expired  no trigger before 13:30
    """
    risk = abs(plan["trigger"] - plan["stop"])
    near = (plan["side"] * (last - plan["trigger"]) <= PARAMS["max_chase_r"] * risk
            and plan["side"] * (last - plan["stop"]) > 0)
    open_for_entries = now.time() < LAST_ENTRY
    st = res["state"]
    if st == "wait":
        if not open_for_entries:
            return "expired"
        if plan["type"] == "stop":
            return "wait"
        return "enter" if near else "late"
    if st == "open":
        # a bar's label is its start, so an entry in the last finished bar is <= 5 min old
        fresh = _mins(res["entry_time"], now) <= FRESH_MIN
        return "enter" if fresh and near and open_for_entries else "active"
    return {"missed": "late", "none": "expired", "target": "target", "stop": "stopped",
            "time": "closed"}[st]


STATE_ORDER = {"enter": 0, "wait": 1, "active": 2, "target": 3, "stopped": 4, "closed": 5,
               "late": 6, "expired": 7}


def live_update(plan: dict, bars: dict[str, pd.DataFrame], bt: dict | None, cost_pct: float,
                now: dt.datetime | None = None) -> dict[str, Any] | None:
    """Today's ideas from the bars so far. Setups and simulated trades use finished bars only;
    the bar still forming is used just for the last price. None if today has no 09:30 yet."""
    now = now or dt.datetime.now(ZoneInfo(IST))
    nb = bars.get(NIFTY)
    if nb is None or nb.empty or nb.index[-1].date() != now.date():
        return None
    today = now.date()
    cut = pd.Timestamp(now).tz_convert(IST) - pd.Timedelta(minutes=BAR_MIN)
    full = {s: b[b.index <= cut] for s, b in bars.items()}
    full = {s: b for s, b in full.items() if len(b)}
    if NIFTY not in full or full[NIFTY].index[-1].date() != today:
        return None
    nd = split_days(full[NIFTY], today)[today]
    if opening(nd) is None:
        return None
    # how far the prices really run (Yahoo can lag), never later than the clock
    data_to = min(nb.index[-1] + pd.Timedelta(minutes=BAR_MIN),
                  pd.Timestamp(now).tz_convert(IST)).tz_localize(None).to_pydatetime()
    moves = Moves(full, plan["sector_of"])
    last_ts = full[NIFTY].index[-1]
    ideas = []
    for s, c in plan["ctx_all"].items():
        b = full.get(s)
        if b is None or b.index[-1].date() != today:
            continue
        dd = daily_from_intraday(b)
        prev = dd.iloc[-2][["high", "low", "close"]].to_dict() if len(dd) > 1 else c["prev"]
        day = split_days(b, today)[today]
        if abs(day.o[0] / prev["close"] - 1) > MAX_GAP:
            continue
        last = float(bars[s].close.iloc[-1])
        sec = plan["sector_of"].get(s, "Other")
        for pl in plans_for_day(c, prev, day):
            res = simulate(day, pl, cost_pct)
            state = live_state(res, pl, last, data_to)
            at = last_ts if "r" not in res else pd.Timestamp(
                f"{today} {res['entry_time']}", tz=IST) - pd.Timedelta(minutes=BAR_MIN)
            n, sm = moves.at(sec, at)
            aligned = is_aligned(pl["side"], n, sm)
            ev = evidence(bt, pl["setup"], aligned)
            risk = abs(pl["trigger"] - pl["stop"])
            pnl = None
            if "r" in res:  # open trades are marked to the last price
                px = last if res["state"] == "open" else res["exit"]
                pnl = pl["side"] * (px / res["fill"] - 1) * 100 - cost_pct
            ideas.append({
                "symbol": s, "name": plan["names"].get(s), "sector": sec,
                "setup": pl["setup"], "segment": SETUPS[pl["setup"]]["segment"],
                "side": "long" if pl["side"] == 1 else "short", "type": pl["type"],
                "entry": round(pl["trigger"], 2), "stop": round(pl["stop"], 2),
                "target1": round(pl["target1"], 2), "target": round(pl["target"], 2),
                "risk_pct": round(risk / pl["trigger"] * 100, 2),
                "reward_r": round(abs(pl["target"] - pl["trigger"]) / risk, 1),
                "last": round(last, 2),
                "away_pct": round(pl["side"] * (pl["trigger"] / last - 1) * 100, 2),
                "state": state, "why": res.get("why"), "signal_time": pl.get("sig_time"),
                "fill": round(res["fill"], 2) if "fill" in res else None,
                "entry_time": res.get("entry_time"), "exit_time": res.get("exit_time"),
                "exit": round(res["exit"], 2) if "r" in res and res["state"] != "open" else None,
                "t1_time": res.get("t1_time"),
                "pnl_pct": None if pnl is None else round(pnl, 3),
                "nifty_move": None if n is None else round(n, 2),
                "sector_move": None if sm is None else round(sm, 2),
                "aligned": aligned, "verdict": ev["verdict"], "edge_r": ev.get("avg_r"),
                "win_rate": ev.get("win_rate"), "trades": ev["trades"],
                "days": ev.get("days", 0)})
    # agreeing setups on the same stock and side, and the ranking
    keys: dict[tuple, set] = {}
    for x in ideas:
        keys.setdefault((x["symbol"], x["side"]), set()).add(x["setup"])
    for x in ideas:
        x["also"] = sorted(keys[(x["symbol"], x["side"])] - {x["setup"]})
        x["passes"] = x["aligned"] and x["verdict"] == "promising"
    ideas.sort(key=lambda x: (STATE_ORDER[x["state"]], not x["passes"], not x["aligned"],
                              -(x["edge_r"] if x["edge_r"] is not None else -9),
                              abs(x["away_pct"]), x["symbol"]))
    sessions = [d for d in daily_from_intraday(full[NIFTY]).index if d < today]
    prev_session = str(sessions[-1]) if sessions else plan["based_on"]
    stale = plan["based_on"] < prev_session
    best, seen = [], set()
    for x in [] if stale else ideas:  # trends and quiet days would be from the wrong session
        if x["passes"] and x["state"] in ("enter", "wait") and x["symbol"] not in seen:
            seen.add(x["symbol"])
            best.append(f"{x['symbol']}|{x['setup']}")
    nm = moves.nifty.loc[:last_ts]
    sec_now = moves.sector.loc[last_ts].dropna().sort_values(ascending=False)
    return {"date": str(today), "as_of": data_to.strftime("%H:%M"),
            "data_to": data_to.isoformat(timespec="minutes"),
            "phase": phase_of(data_to.time()),
            "nifty": {"last": round(float(nb.close.iloc[-1]), 2),
                      "move_pct": round(float(nm.iloc[-1]), 2)},
            "sectors": [{"sector": k, "move_pct": round(float(v), 2)}
                        for k, v in sec_now.items()],
            "best": best[:3], "ideas": ideas, "prev_session": prev_session,
            "plan_stale": stale}


# ------------------------------------------------------------------ orchestration
def snapshot_path(cfg: AppConfig) -> Path:
    return cfg.path("data/snapshot") / "intraday.json"


def load_backtest(cfg: AppConfig, store, plan: dict, cost: float) -> dict | None:
    """This week's backtest, from the cache or recomputed."""
    path = intraday_dir(cfg) / "backtest.json"
    week = list(dt.date.today().isocalendar()[:2])
    old = json.loads(path.read_text()) if path.exists() else {}
    if old.get("version") == BT_VERSION and old.get("cost_pct") == cost \
            and old.get("week") == week:
        return old
    try:
        syms = sorted(plan["sector_of"])
        bt = backtest(cached_bars(cfg, syms), _load_daily(store, syms), plan["sector_of"], cost)
    except Exception:
        log.exception("intraday backtest failed")
        return old if old.get("version") == BT_VERSION else None
    bt.update({"week": week, "version": BT_VERSION})
    path.write_text(json.dumps(bt))
    return bt


def update_daily(cfg: AppConfig, store) -> None:
    """Bring the Nifty 100 and the index up to the last finished session, if they are behind.
    Without this a quick refresh would use old trends whenever the evening run was late."""
    from backend.data.providers import make_provider
    from backend.data.universe import load_universe
    from backend.data.updater import DataUpdater, last_complete_session

    syms = [m.symbol for m in load_universe(cfg.path(cfg.data.universes_dir), "nifty100")]
    have = [d for d in store.last_dates(syms).values() if d is not None]
    if have and sorted(have)[len(have) // 2] >= last_complete_session():
        return
    rep = DataUpdater(make_provider(cfg), store, cfg.data).update(syms, "nifty100")
    log.info("intraday: daily prices were behind: %s", rep.summary())


def run(mode: str = "plan", cfg: AppConfig | None = None) -> dict:
    """mode "plan": watchlist and backtest. mode "morning": also today's live ideas."""
    from backend.core.db import get_engine
    from backend.data.store import PriceStore

    cfg = cfg or get_config()
    store = PriceStore(get_engine())
    if mode == "morning":
        try:
            update_daily(cfg, store)
        except Exception:  # carry on; the page warns when the daily data is behind
            log.exception("daily price update failed")
    summary = cfg.path("data/snapshot") / "summary.json"
    sectors = json.loads(summary.read_text()).get("sectors") if summary.exists() else None
    plan = build_plan(store, cfg, sectors)
    cost = cfg.backtest.intraday_cost_pct
    bt = load_backtest(cfg, store, plan, cost)
    live = None
    if mode == "morning":
        bars = fetch_bars([*sorted(plan["sector_of"]), NIFTY], period="5d")
        live = live_update(plan, bars, bt, cost)
        if live is None:
            log.info("intraday: no 09:30 data for today yet (holiday, weekend or too early)")
    out = {"built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"), "mode": mode,
           **{k: v for k, v in plan.items() if k not in ("sector_of", "ctx_all", "names")},
           "live": live, "backtest": bt, "segments": SEGMENTS, "setups": SETUPS,
           "params": PARAMS}
    p = snapshot_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out))
    if live:
        try:
            alerts.notify(live, intraday_dir(cfg) / "alerts.json")
        except Exception:  # an alert problem must never lose the update itself
            log.exception("alerts failed")
    return out


def auto_mode(now: dt.datetime | None = None) -> str:
    """'morning' on a weekday between 09:30 and 15:30 IST, else 'plan'."""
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
    m = out["live"]
    print(json.dumps({"watchlist": len(out["watchlist"]), "market": out["market"]["bias"],
                      "live": m and {"as_of": m["as_of"], "ideas": len(m["ideas"]),
                                     "best": m["best"]}}))


if __name__ == "__main__":
    main()
