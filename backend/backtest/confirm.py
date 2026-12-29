"""Do open interest and delivery help the share strategies? Each one with and without filters.

    python -m backend.backtest.confirm [--strategy KEY] [--force]

Every share strategy runs on NSE's own prices, and only on days its stock was in F&O and both
the open interest tag and the delivery figure are known. The filters then keep or drop those
same signals, so every comparison is on the same stocks and the same dates. Costs, exits and
the one-trade-per-stock rule are those of the normal backtest. A skipped signal frees the
stock for a later one, exactly as it would in real use.

The filters (FILTERS) were fixed before any result was seen, and are the same for every
strategy. Time split as in fno_report: tuning, validation, and a final test that stays locked.
Many comparisons are made, so a few look good by luck: `chance` says about how many.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import multiprocessing as mp
import sys
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from backend import indicators as ind
from backend.backtest.data import BacktestData, market_bull
from backend.backtest.engine import SimConfig
from backend.backtest.fno_report import (
    MIN_TRADES,
    history_complete,
    mean_ci,
    r2,
    report_dir,
    settings_log,
    test_data,
)
from backend.backtest.report import run_trades
from backend.core.config import AppConfig, get_config
from backend.data.fno_frame import FnoStock
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore
from backend.indicators.oi_tags import TAGS, oi_tag
from backend.strategies.base import Strategy
from backend.strategies.registry import load_strategies

log = logging.getLogger(__name__)
VERSION = 1
FILE = "confirm.json"
RANK_POOL = "nifty500"  # relative strength is ranked among these stocks and the F&O ones
PERIODS = ("tuning", "validation", "both")
COLS = ["strategy", "symbol", "signal_date", "exit_date", "exit_reason", "r", "ret_pct", "win"]


@dataclass(frozen=True)
class Filter:
    key: str
    name: str
    rule: str


def filters(cfg: AppConfig) -> list[Filter]:
    x = cfg.fno.confirm.min_deliv_x
    more = "above its 20-day average" if x == 1 else f"at least {x:g}x its 20-day average"
    return [
        Filter("long_buildup", "Long buildup", "Price up and open interest up that day"),
        Filter("no_short_buildup", "Not short buildup",
               "Leaves out days when the price fell while open interest rose"),
        Filter("delivery", "Higher delivery", f"Delivery % {more}"),
        Filter("both", "Long buildup + higher delivery", "Both of the above on the same day"),
    ]


def keep(t: pd.DataFrame, key: str, cfg: AppConfig) -> pd.Series:
    """Which signals a filter lets through. Tag and delivery are those of the signal day."""
    x = cfg.fno.confirm.min_deliv_x
    deliv = t["deliv_x"] > x if x == 1 else t["deliv_x"] >= x
    return {"none": pd.Series(True, index=t.index), "long_buildup": t["tag"] == "long_buildup",
            "no_short_buildup": t["tag"] != "short_buildup", "delivery": deliv,
            "both": (t["tag"] == "long_buildup") & deliv}[key]


# ------------------------------------------------------------------ trades
def share_data(stocks: dict[str, FnoStock], nifty: pd.Series, pool: dict[str, pd.DataFrame],
               info: pd.DataFrame, cfg: AppConfig) -> BacktestData:
    """The F&O stocks in the form the share backtest reads. `pool`: other stocks, used only
    to rank relative strength."""
    fc, tg = cfg.filters, cfg.fno.tags
    frames, rs3, rs6 = {}, {}, {}
    for sym, s in stocks.items():
        f = s.f.copy()
        f["tag"] = oi_tag(f["close"].pct_change(fill_method=None) * 100, f["oi_chg_pct"],
                          tg.price_pct, tg.oi_pct)
        turnover = ind.turnover_avg(f["close"], f["volume"], fc.turnover_lookback)
        f["filter_ok"] = (f["member"] & (f["close"] >= fc.min_price) & f["tag"].notna()
                          & f["deliv_x"].notna() & (turnover >= fc.min_avg_turnover_cr * 1e7))
        frames[sym] = f
    closes = {**{k: v["close"] for k, v in pool.items()}, **{k: v["close"]
                                                             for k, v in frames.items()}}
    for sym, c in closes.items():
        rs3[sym] = ind.relative_strength(c, nifty, 63)
        rs6[sym] = ind.relative_strength(c, nifty, 126)
    r3, r6 = (pd.DataFrame(x).rank(axis=1, pct=True).mul(100).round(0) for x in (rs3, rs6))
    return BacktestData(frames=frames, bench=nifty, market_bull=market_bull(nifty), rs3=r3,
                        rs6=r6, info=info,
                        anomalies={k: tuple(s.events) for k, s in stocks.items() if s.events})


def signal_trades(data: BacktestData, strat: Strategy, sim: SimConfig) -> pd.DataFrame:
    """Every signal as its own trade, overlapping ones included, with that day's tag."""
    t = run_trades(data, strat, sim)[COLS]
    if t.empty:
        return t.assign(tag=None, deliv_x=np.nan)
    parts = []
    for sym, g in t.groupby("symbol"):
        day = pd.to_datetime(g["signal_date"])
        parts.append(g.assign(**{c: data.frames[sym][c].reindex(day).to_numpy()
                                 for c in ("tag", "deliv_x")}))
    return pd.concat(parts, ignore_index=True)


def one_at_a_time(t: pd.DataFrame) -> pd.DataFrame:
    """At most one open trade per stock, oldest signal first, like the normal backtest."""
    t = t.sort_values(["symbol", "signal_date"])
    ok, last, out = np.zeros(len(t), bool), None, ""
    for i, (sym, sig, ex) in enumerate(zip(t["symbol"], t["signal_date"], t["exit_date"],
                                           strict=True)):
        if sym != last or sig > out:
            ok[i], last, out = True, sym, ex
    t = t[ok]
    return t[t["exit_reason"] != "jump"]  # held through a demerger: the result is unknown


# ------------------------------------------------------------------ comparison
def brief(t: pd.DataFrame) -> dict[str, Any]:
    if t.empty:
        return {"trades": 0, "enough": False}
    gain, loss = t.loc[t["r"] > 0, "r"].sum(), -t.loc[t["r"] <= 0, "r"].sum()
    return {"trades": len(t), "enough": len(t) >= MIN_TRADES, "ci": mean_ci(t),
            "expectancy_r": r2(t["r"].mean(), 3), "win_rate": r2(t["win"].mean() * 100, 1),
            "expectancy_pct": r2(t["ret_pct"].mean()),
            "profit_factor": r2(gain / loss) if loss else None}


def diff_ci(base: pd.DataFrame, kept: pd.DataFrame, runs: int = 2000) -> list[float] | None:
    """95% range for (average with the filter) - (average without). Whole months are drawn,
    the same ones for both sides."""
    def monthly(t):
        return t.groupby(pd.to_datetime(t["signal_date"]).dt.to_period("M"))["r"].agg(
            ["sum", "count"])

    b, k = monthly(base), monthly(kept)
    if len(b) < 6 or len(k) < 6:
        return None
    months = b.index.union(k.index)
    x = np.hstack([m.reindex(months, fill_value=0).to_numpy(dtype=float) for m in (b, k)])
    pick = np.random.default_rng(7).integers(0, len(x), (runs, len(x)))
    tot = x[pick].sum(axis=1)
    tot = tot[(tot[:, 1] > 0) & (tot[:, 3] > 0)]
    lo, hi = np.percentile(tot[:, 2] / tot[:, 3] - tot[:, 0] / tot[:, 1], [2.5, 97.5])
    return [r2(lo, 3), r2(hi, 3)]


def split(t: pd.DataFrame, tune_end: dt.date) -> dict[str, pd.DataFrame]:
    early = t["signal_date"] <= tune_end.isoformat()
    return {"tuning": t[early], "validation": t[~early], "both": t}


def verdict(kept: dict, diff: dict) -> str:
    """helped / hurt: the same direction in both periods, and the range for both together
    leaves out zero. few: under 100 filtered trades in either period."""
    if not (kept["tuning"]["enough"] and kept["validation"]["enough"]):
        return "few"
    a, b, ci = diff["tuning"], diff["validation"], diff["ci"]
    if ci and a > 0 and b > 0 and ci[0] > 0:
        return "helped"
    if ci and a < 0 and b < 0 and ci[1] < 0:
        return "hurt"
    return "unclear"


def compare(signals: pd.DataFrame, cfg: AppConfig) -> dict[str, Any]:
    """One strategy: without a filter, with each filter, and by tag."""
    end = cfg.fno.futures.tune_end
    base_t = one_at_a_time(signals)
    base = split(base_t, end)
    out: dict[str, Any] = {"base": {p: brief(base[p]) for p in PERIODS}, "filters": {},
                           "tags": {}}
    for flt in filters(cfg):
        t = one_at_a_time(signals[keep(signals, flt.key, cfg)])
        part = split(t, end)
        res = {p: brief(part[p]) for p in PERIODS}
        diff: dict[str, Any] = {
            p: r2(part[p]["r"].mean() - base[p]["r"].mean(), 3)
            if len(part[p]) and len(base[p]) else None for p in PERIODS}
        diff["ci"] = diff_ci(base_t, t)
        out["filters"][flt.key] = {
            **res, "diff": diff, "verdict": verdict(res, diff),
            "kept_pct": r2(100 * len(t) / len(base_t), 0) if len(base_t) else None}
    for tag in TAGS:
        out["tags"][tag] = {
            p: {"trades": len(g := base[p][base[p]["tag"] == tag]),
                "expectancy_r": r2(g["r"].mean(), 3)} for p in PERIODS}
    return out


# ------------------------------------------------------------------ running it
def strategy_key(s: Strategy, cfg: AppConfig) -> str:
    c, b = cfg.fno.futures, cfg.backtest
    params = {k: float(v) if isinstance(v, int) and not isinstance(v, bool) else v
              for k, v in s.params.items()}
    blob = json.dumps({
        "v": VERSION, "s": s.key, "p": params, "f": cfg.filters.model_dump(),
        "tags": cfg.fno.tags.model_dump(), "confirm": cfg.fno.confirm.model_dump(),
        "cost": [b.round_trip_cost_pct, b.slippage_bps],
        "dates": [c.start, c.tune_end, c.validation_end],
    }, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


_JOB: tuple[BacktestData, SimConfig] | None = None


def _init(data: BacktestData, sim: SimConfig) -> None:
    global _JOB
    _JOB = data, sim


def _work(job: tuple[Strategy, list[str]]) -> pd.DataFrame:
    data, sim = _JOB
    part = BacktestData(**{**data.__dict__, "frames": {s: data.frames[s] for s in job[1]}})
    return signal_trades(part, job[0], sim)


def all_signals(data: BacktestData, strats: list[Strategy], sim: SimConfig,
                workers: int = 4) -> dict[str, pd.DataFrame]:
    syms = sorted(data.frames)
    chunks = [syms[i::8] for i in range(8) if syms[i::8]]
    jobs = [(s, c) for s in strats for c in chunks]
    _init(data, sim)
    if workers > 1 and len(syms) > 8:
        fork = "fork" in mp.get_all_start_methods()
        with mp.get_context("fork" if fork else "spawn").Pool(
                workers, None if fork else _init, () if fork else (data, sim)) as pool:
            res = pool.map(_work, jobs, chunksize=1)
    else:
        res = [_work(j) for j in jobs]
    out: dict[str, list] = {}
    for (s, _), t in zip(jobs, res, strict=True):
        out.setdefault(s.key, []).append(t)
    return {k: pd.concat(v, ignore_index=True) for k, v in out.items()}


def load_saved(cfg: AppConfig) -> dict[str, Any]:
    p = report_dir(cfg) / FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def finish(cfg: AppConfig, rows: dict[str, dict], strats: list[Strategy]) -> dict[str, Any]:
    """The whole report: one entry per strategy plus the totals."""
    c = cfg.fno.futures
    flt = [f.__dict__ for f in filters(cfg)]
    for f in flt:
        v = [r["filters"][f["key"]]["verdict"] for r in rows.values()]
        f["verdicts"] = {k: v.count(k) for k in ("helped", "hurt", "unclear", "few")}
    judged = sum(sum(f["verdicts"].values()) - f["verdicts"]["few"] for f in flt)
    return {
        "start": c.start.isoformat(), "tune_end": c.tune_end.isoformat(),
        "validation_end": c.validation_end.isoformat(), "filters": flt,
        "comparisons": len(flt) * len(rows), "judged": judged,
        "chance": r2(judged * 0.025, 1),  # a 95% range is above zero by luck 2.5% of the time
        "strategies": {s.key: {"number": s.number, "name": s.name, "category": s.category,
                               **rows[s.key]} for s in strats if s.key in rows},
    }


def run(store: PriceStore, cfg: AppConfig, force: bool = False,
        only: list[str] | None = None, workers: int = 4) -> dict[str, Any] | None:
    """The saved report, with strategies worked out again where their rules changed and the
    futures history is loaded. Otherwise the last result is kept and marked `outdated`."""
    strats = load_strategies(cfg.strategies, "cash")
    old = load_saved(cfg).get("strategies", {})
    keys = {s.key: strategy_key(s, cfg) for s in strats}
    rows = {k: {**v, "outdated": v["cache_key"] != keys[k]} for k, v in old.items()
            if k in keys}
    todo = [s for s in strats if (not only or s.key in only)
            and (force or s.key not in rows or rows[s.key]["outdated"])]
    if todo and not history_complete(FnoStore(store.engine), cfg.fno.futures):
        log.warning("open interest filters: futures history is incomplete, not tested")
        todo = []
    if todo:
        stocks, _, nifty = test_data(store, cfg)
        end = cfg.fno.futures.validation_end
        pool = store.load_many([s for s in store.get_symbols(RANK_POOL) if s not in stocks],
                               end=end)
        data = share_data(stocks, nifty, {k: v for k, v in pool.items() if len(v) > 60},
                          store.symbol_info(), cfg)
        b = cfg.backtest
        sim = SimConfig(round_trip_cost_pct=b.round_trip_cost_pct, slippage_bps=b.slippage_bps,
                        start=pd.Timestamp(cfg.fno.futures.start), overlap=True)
        sig = all_signals(data, todo, sim, workers)
        for s in todo:
            rows[s.key] = {**compare(sig[s.key], cfg), "cache_key": keys[s.key],
                           "outdated": False}
            _log(cfg, s, rows[s.key])
    if not rows:
        return None
    rep = finish(cfg, rows, strats)
    if todo:
        (report_dir(cfg) / FILE).write_text(json.dumps(rep, separators=(",", ":")),
                                            encoding="utf-8")
    return rep


def _log(cfg: AppConfig, s: Strategy, row: dict) -> None:
    """Add this comparison to the list of everything ever tried."""
    log_rows, key = settings_log(cfg), "f-" + row["cache_key"]
    if any(x["key"] == key for x in log_rows):
        return
    log_rows.append({
        "key": key, "strategy": f"{s.key} with filters",
        "first_run": dt.date.today().isoformat(), "params": s.params,
        "settings": {**cfg.fno.tags.model_dump(), **cfg.fno.confirm.model_dump()},
        "filters": list(row["filters"]),
        "tuning": {k: {"trades": f["tuning"]["trades"],
                       "expectancy_r": f["tuning"].get("expectancy_r")}
                   for k, f in row["filters"].items()},
    })
    (report_dir(cfg) / "settings_log.json").write_text(
        json.dumps(log_rows, indent=1, default=str) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    from backend.core.db import get_engine
    from backend.core.logging import setup_logging

    ap = argparse.ArgumentParser(prog="backend.backtest.confirm")
    ap.add_argument("--strategy", action="append")
    ap.add_argument("--force", action="store_true", help="ignore the saved report")
    a = ap.parse_args(argv)
    setup_logging()
    rep = run(PriceStore(get_engine()), get_config(), a.force, a.strategy)
    if not rep:
        print("Nothing tested: load the futures history first (backend.data.fno_cli update).")
        return 1
    print(f"Signals up to {rep['validation_end']}; everything later is locked. Average R per "
          "trade, tuning / validation.")
    for s in rep["strategies"].values():
        b = s["base"]
        print(f"\n{s['number']:>2}. {s['name']}: no filter "
              f"{b['tuning'].get('expectancy_r') or 0:+.3f} ({b['tuning']['trades']}) / "
              f"{b['validation'].get('expectancy_r') or 0:+.3f} ({b['validation']['trades']})")
        for k, f in s["filters"].items():
            d, t, v = f["diff"], f["tuning"], f["validation"]
            print(f"    {k:17} {t.get('expectancy_r') or 0:+.3f} ({t['trades']:>5}) / "
                  f"{v.get('expectancy_r') or 0:+.3f} ({v['trades']:>4})  difference "
                  f"{d['both'] or 0:+.3f} {d['ci']}  {f['verdict']}")
    for f in rep["filters"]:
        print(f["name"], f["verdicts"])
    print(f"{rep['judged']} comparisons with enough trades; about {rep['chance']} would look "
          "helpful by luck alone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
