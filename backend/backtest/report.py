"""Backtest reports: full period, walk-forward (in-sample vs out-of-sample), market regime
and year breakdowns, mean reversion with and without stops, ranking, and a disk cache.

    python -m backend.backtest.report [--strategy KEY ...] [--force] [--workers 4]
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import multiprocessing as mp
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd

from backend.backtest.data import BacktestData, load_backtest_data
from backend.backtest.engine import SimConfig, run_symbol
from backend.backtest.metrics import group_stats, portfolio_sim, trade_stats
from backend.core.config import AppConfig, get_config
from backend.strategies.base import SeriesContext, Strategy
from backend.strategies.registry import load_strategies

log = logging.getLogger(__name__)
ENGINE_VERSION = 2
SURVIVORSHIP_NOTE = (
    "Universe is today's index membership applied to the past (survivorship bias): stocks "
    "that were dropped or delisted are missing, so results are flattered, most of all for "
    "breakout and momentum strategies."
)


def backtest_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/backtests")
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_trades(data: BacktestData, strat: Strategy, sim: SimConfig) -> pd.DataFrame:
    rows = []
    for sym, f in data.frames.items():
        idx = f.index
        uni = data.info.loc[sym, "universes"] if sym in data.info.index else ""
        sctx = SeriesContext(
            symbol=sym,
            market_bull=data.market_bull.reindex(idx).ffill().fillna(False).astype(bool),
            rs_rank_3m=_col(data.rs3, sym, idx),
            rs_rank_6m=_col(data.rs6, sym, idx),
            universes=tuple((uni or "").split(",")),
        )
        sector = data.info.loc[sym, "industry"] if sym in data.info.index else None
        rows += [t.to_dict() for t in run_symbol(sym, f, strat, sctx, data.bench, sector,
                                                 data.anomalies.get(sym, ()), sim)]
    cols = ["symbol", "strategy", "signal_date", "entry_date", "exit_date", "entry", "exit",
            "stop", "target1", "target2", "risk", "ret_pct", "r", "hold_days", "exit_reason",
            "hit_t1", "win", "regime", "sector", "rs6", "features"]
    return pd.DataFrame(rows, columns=cols)


def _col(panel: pd.DataFrame, sym: str, idx: pd.DatetimeIndex) -> pd.Series:
    return panel[sym].reindex(idx) if sym in panel else pd.Series(float("nan"), index=idx)


def build_report(
    trades: pd.DataFrame, cfg: AppConfig, start: pd.Timestamp, end: pd.Timestamp,
) -> dict[str, Any]:
    """Statistics for one trade list over [start, end]."""
    years = max((end - start).days / 365.25, 1e-9)
    s = cfg.sizing
    port = portfolio_sim(trades, s.capital, s.risk_pct, s.max_position_pct,
                         cfg.backtest.max_concurrent_positions, start, end)
    return {**trade_stats(trades, years), **{k: v for k, v in port.items()}}


def strategy_report(
    data: BacktestData, strat: Strategy, cfg: AppConfig,
    start: dt.date | None = None, end: dt.date | None = None,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Full report for one strategy. Returns (report, trades)."""
    t0 = time.time()
    bt = cfg.backtest
    first = max(data.bench.index[0], pd.Timestamp(start)) if start else data.bench.index[0]
    last = min(data.last_date, pd.Timestamp(end)) if end else data.last_date
    sim = SimConfig(bt.round_trip_cost_pct, bt.slippage_bps, True, first, last)
    trades = run_trades(data, strat, sim)
    rep: dict[str, Any] = {
        "strategy": strat.key, "name": strat.name, "number": strat.number,
        "category": strat.category, "params": strat.params,
        "start": first.date().isoformat(), "end": last.date().isoformat(),
        "universe": data.universe, "symbols": len(data.frames),
        "costs": {"round_trip_cost_pct": bt.round_trip_cost_pct,
                  "slippage_bps": bt.slippage_bps},
        "full": build_report(trades, cfg, first, last),
    }
    # walk-forward: first in_sample_pct of the period vs the rest (by signal date)
    split = first + (last - first) * (bt.in_sample_pct / 100)
    sd = pd.to_datetime(trades["signal_date"]) if len(trades) else pd.Series(dtype="datetime64[ns]")
    is_t, oos_t = trades[sd <= split], trades[sd > split]
    rep["in_sample"] = {"start": rep["start"], "end": split.date().isoformat(),
                        **build_report(is_t, cfg, first, split)}
    rep["out_of_sample"] = {"start": split.date().isoformat(), "end": rep["end"],
                            **build_report(oos_t, cfg, split, last)}
    rep["oos_flag"] = oos_flag(rep["in_sample"], rep["out_of_sample"], bt.oos_degradation_flag_pct)
    if len(trades):
        rep["by_regime"] = group_stats(trades, trades["regime"].fillna("unknown"))
        rep["by_year"] = group_stats(trades, pd.to_datetime(trades["entry_date"]).dt.year)
        rep["exit_reasons"] = trades["exit_reason"].value_counts().to_dict()
    if strat.category == "mean_reversion" or strat.exit_plan().kind in ("rule", "gap_fill"):
        ns = SimConfig(bt.round_trip_cost_pct, bt.slippage_bps, False, first, last)
        nt = run_trades(data, strat, ns)
        rep["without_stops"] = build_report(nt, cfg, first, last)
        rep["without_stops"].pop("equity_curve", None)
    rep["survivorship_note"] = SURVIVORSHIP_NOTE
    rep["generated_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    rep["runtime_s"] = round(time.time() - t0, 1)
    return rep, trades


def oos_flag(is_: dict, oos: dict, pct: float) -> str | None:
    """Flag a sharp out-of-sample deterioration. Nothing here is optimised on the in-sample
    data, so this is a stability check, not a test of fitted parameters."""
    if not is_.get("trades") or not oos.get("trades"):
        return "too few trades to compare" if is_.get("trades") or oos.get("trades") else None
    ei, eo = is_.get("expectancy_r") or 0, oos.get("expectancy_r") or 0
    if ei > 0 and eo < ei * (1 - pct / 100):
        return f"OOS expectancy {eo:+.2f}R vs {ei:+.2f}R in-sample (down more than {pct:g}%)"
    if ei > 0 and eo <= 0:
        return f"OOS expectancy turned negative ({eo:+.2f}R)"
    return None


def rank_key(rep: dict) -> tuple:
    """Rank by expectancy (R), then profit factor; never by win rate."""
    f = rep.get("full", {})
    return (-(f.get("expectancy_r") or -99), -(f.get("profit_factor") or 0))


# ------------------------------------------------------------------ cache
def cache_key(strat: Strategy, cfg: AppConfig, data: BacktestData, start, end) -> str:
    blob = json.dumps({
        "v": ENGINE_VERSION, "s": strat.key, "p": strat.params, "bt": cfg.backtest.model_dump(),
        "sz": cfg.sizing.model_dump(), "f": cfg.filters.model_dump(), "u": data.universe,
        "n": len(data.frames), "d": data.last_date.isocalendar()[:2],
        "start": str(start), "end": str(end),
    }, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def save(rep: dict, trades: pd.DataFrame, cfg: AppConfig, key: str) -> None:
    d = backtest_dir(cfg)
    rep = {**rep, "cache_key": key}
    (d / f"{rep['strategy']}.json").write_text(json.dumps(rep, default=str))
    t = trades.copy()
    t["features"] = t["features"].map(lambda x: json.dumps(x, default=str))
    t.to_csv(d / f"{rep['strategy']}_trades.csv.gz", index=False)


def load_report(cfg: AppConfig, key: str) -> dict | None:
    p = backtest_dir(cfg) / f"{key}.json"
    return json.loads(p.read_text()) if p.exists() else None


def load_all_reports(cfg: AppConfig) -> dict[str, dict]:
    out = {}
    for p in sorted(backtest_dir(cfg).glob("*.json")):
        try:
            r = json.loads(p.read_text())
            out[r["strategy"]] = r
        except (ValueError, KeyError):
            continue
    return out


def load_trades(cfg: AppConfig, key: str) -> pd.DataFrame:
    p = backtest_dir(cfg) / f"{key}_trades.csv.gz"
    if not p.exists():
        return pd.DataFrame()
    t = pd.read_csv(p)
    t["features"] = t["features"].map(lambda s: json.loads(s) if isinstance(s, str) else {})
    return t


# ------------------------------------------------------------------ runner
_DATA: BacktestData | None = None
_CFG: AppConfig | None = None


def _work(strat: Strategy) -> tuple[dict, pd.DataFrame]:
    assert _DATA is not None and _CFG is not None
    return strategy_report(_DATA, strat, _CFG)


def _init(data: BacktestData, cfg: AppConfig) -> None:
    global _DATA, _CFG
    _DATA, _CFG = data, cfg


def run_all(
    cfg: AppConfig, data: BacktestData, strategies: list[Strategy], force: bool = False,
    workers: int = 4,
) -> dict[str, dict]:
    """Run (or reuse cached) reports for the given strategies, in parallel."""
    global _DATA, _CFG
    todo, out = [], {}
    for s in strategies:
        key = cache_key(s, cfg, data, None, None)
        cached = load_report(cfg, s.key)
        if not force and cached and cached.get("cache_key") == key:
            out[s.key] = cached
        else:
            todo.append((s, key))
    if todo:
        _DATA, _CFG = data, cfg
        keys = {s.key: k for s, k in todo}
        if workers > 1 and len(todo) > 1:
            # Windows has no fork: there each worker gets its own copy of the data
            fork = "fork" in mp.get_all_start_methods()
            with mp.get_context("fork" if fork else "spawn").Pool(
                    min(workers, len(todo)), None if fork else _init,
                    () if fork else (data, cfg)) as pool:
                results = pool.map(_work, [s for s, _ in todo], chunksize=1)
        else:
            results = [_work(s) for s, _ in todo]
        for rep, trades in results:
            save(rep, trades, cfg, keys[rep["strategy"]])
            out[rep["strategy"]] = {**rep, "cache_key": keys[rep["strategy"]]}
            log.info("backtest %s: %s trades, %.1fs", rep["strategy"],
                     rep["full"].get("trades"), rep["runtime_s"])
    return out


def main(argv: list[str] | None = None) -> int:
    from backend.core.db import get_engine
    from backend.core.logging import setup_logging
    from backend.data.store import PriceStore

    ap = argparse.ArgumentParser(prog="backend.backtest.report")
    ap.add_argument("--strategy", action="append", help="strategy key (repeatable)")
    ap.add_argument("--universe")
    ap.add_argument("--force", action="store_true", help="ignore the cache")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    setup_logging()
    cfg = get_config()
    strats = load_strategies(cfg.strategies, "cash")
    if args.strategy:
        strats = [s for s in strats if s.key in args.strategy]
    data = load_backtest_data(PriceStore(get_engine()), cfg, args.universe)
    reps = run_all(cfg, data, strats, args.force, args.workers)
    print(f"{'strategy':20} {'trades':>7} {'win%':>6} {'expR':>6} {'PF':>5} {'CAGR':>6} "
          f"{'maxDD':>6} {'OOS expR':>8}  flag")
    for r in sorted(reps.values(), key=rank_key):
        f, o = r["full"], r["out_of_sample"]
        print(f"{r['strategy']:20} {f.get('trades', 0):>7} {f.get('win_rate') or 0:>6.1f} "
              f"{f.get('expectancy_r') or 0:>6.2f} {f.get('profit_factor') or 0:>5.2f} "
              f"{f.get('cagr_pct') or 0:>6.1f} {f.get('max_drawdown_pct') or 0:>6.1f} "
              f"{o.get('expectancy_r') or 0:>8.2f}  {r.get('oos_flag') or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
