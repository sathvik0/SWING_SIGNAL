"""Monte Carlo on backtest trades: how much the result depends on the order and luck of trades.

Input is the list of trades the portfolio simulation actually took (max concurrent
positions, risk-based sizing, limited by available cash), each with the position size it
actually got as a fraction of equity:
    equity *= 1 + fraction * return%
Positions are applied one after another, so the timing overlap between trades is ignored;
results are an approximation of the portfolio's.

Two experiments:
1. Reshuffle (N permutations of the full history). The final equity is unchanged
   (multiplication is order-free); what changes is the drawdown and the losing streaks
   you would have sat through. Shows whether the historical drawdown was lucky.
2. One-year bootstrap (N simulated years). Each year is 12 calendar months drawn with
   replacement from the backtest, keeping every month's trades together, so bad months
   where many trades failed at once (2020, 2022) stay clustered. Gives a range of yearly
   returns and drawdowns, the chance of a losing year, and a fan of equity paths.

Trades are assumed to be representative of the future. They are not: survivorship bias
and edge decay (see the out-of-sample flag) mean real results are likely worse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.backtest.metrics import portfolio_sim
from backend.core.config import AppConfig

MC_VERSION = 2
PCTS = (5, 25, 50, 75, 95)
NOTE = ("Uses the trades the portfolio simulation took, at the position sizes they actually "
        "got (risk %, position cap, available cash), applied one after another. Assumes "
        "the future looks like the backtest; with "
        "survivorship bias and fading edges, real results are likely worse.")


def trade_factors(trades: pd.DataFrame, risk_pct: float, max_position_pct: float) -> np.ndarray:
    """Per-trade equity multipliers under fixed-fractional sizing."""
    stop_pct = (trades["risk"] / trades["entry"]).to_numpy() * 100
    frac = np.minimum(risk_pct / np.maximum(stop_pct, 1e-9), max_position_pct / 100)
    return 1 + frac * trades["ret_pct"].to_numpy() / 100


def max_drawdown(paths: np.ndarray) -> np.ndarray:
    """Max drawdown (negative %) of each row of equity paths (starting value 1 implied)."""
    ones = np.ones((paths.shape[0], 1))
    eq = np.hstack([ones, paths])
    peak = np.maximum.accumulate(eq, axis=1)
    return (eq / peak - 1).min(axis=1) * 100


def longest_losing_streak(losses: np.ndarray) -> np.ndarray:
    """Longest run of True in each row."""
    best = np.zeros(losses.shape[0], dtype=int)
    cur = np.zeros(losses.shape[0], dtype=int)
    for j in range(losses.shape[1]):
        cur = np.where(losses[:, j], cur + 1, 0)
        best = np.maximum(best, cur)
    return best


def _pct(a: np.ndarray) -> dict[str, float]:
    return {f"p{p}": round(float(np.percentile(a, p)), 2) for p in PCTS}


def reshuffle(factors: np.ndarray, n: int, rng: np.random.Generator) -> dict[str, Any]:
    actual_eq = np.cumprod(factors)[None, :]
    actual_dd = float(max_drawdown(actual_eq)[0])
    actual_streak = int(longest_losing_streak((factors < 1)[None, :])[0])
    idx = np.argsort(rng.random((n, len(factors))), axis=1)
    f = factors[idx]
    dd = max_drawdown(np.cumprod(f, axis=1))
    streak = longest_losing_streak(f < 1)
    return {
        "runs": n, "trades": len(factors),
        "actual_max_dd_pct": round(actual_dd, 2), "max_dd_pct": _pct(dd),
        "worst_max_dd_pct": round(float(dd.min()), 2),
        "pct_runs_worse_dd": round(float((dd < actual_dd).mean() * 100), 1),
        "actual_losing_streak": actual_streak, "losing_streak": _pct(streak),
    }


def bootstrap_year(trades: pd.DataFrame, factors: np.ndarray, n: int,
                   rng: np.random.Generator) -> dict[str, Any] | None:
    months = pd.to_datetime(trades["entry_date"]).dt.to_period("M")
    all_months = pd.period_range(months.min(), months.max(), freq="M")
    if len(all_months) < 24:
        return None
    # log-growth per month (months with no trades count as flat)
    logf = pd.Series(np.log(np.maximum(factors, 1e-9)), index=months.values)
    by_month = logf.groupby(level=0).sum().reindex(all_months, fill_value=0.0).to_numpy()
    dd_month = []  # worst intra-month dip relative to the month's start, for drawdowns
    groups = {m: np.log(np.maximum(factors[(months == m).to_numpy()], 1e-9))
              for m in all_months}
    for m in all_months:
        g = groups[m]
        dd_month.append(float(np.min(np.concatenate([[0.0], np.cumsum(g)]))) if len(g) else 0.0)
    dd_month = np.array(dd_month)
    pick = rng.integers(0, len(all_months), size=(n, 12))
    month_log = by_month[pick]
    cum = np.cumsum(month_log, axis=1)
    start = np.hstack([np.zeros((n, 1)), cum[:, :-1]])
    low = start + dd_month[pick]  # lowest point reached inside each month
    eq_end = np.exp(cum)
    eq_low = np.exp(low)
    peak = np.maximum.accumulate(np.hstack([np.ones((n, 1)), eq_end]), axis=1)[:, :-1]
    dd = (np.minimum(eq_low, eq_end) / peak - 1).min(axis=1) * 100
    ret = (eq_end[:, -1] - 1) * 100
    fan = [{"month": 0, **{f"p{p}": 0.0 for p in PCTS}}]
    for j in range(12):
        col = (eq_end[:, j] - 1) * 100
        fan.append({"month": j + 1, **{f"p{p}": round(float(np.percentile(col, p)), 2)
                                       for p in PCTS}})
    return {
        "runs": n, "months_sampled_from": len(all_months),
        "trades_per_year": round(len(trades) / (len(all_months) / 12), 1),
        "return_pct": _pct(ret), "max_dd_pct": _pct(dd),
        "prob_losing_year_pct": round(float((ret < 0).mean() * 100), 1),
        "prob_dd_worse_than_20_pct": round(float((dd < -20).mean() * 100), 1),
        "prob_return_above_15_pct": round(float((ret > 15).mean() * 100), 1),
        "fan": fan,
    }


def monte_carlo(trades: pd.DataFrame, cfg: AppConfig, start: pd.Timestamp, end: pd.Timestamp,
                runs: int = 2000, seed: int = 7) -> dict[str, Any] | None:
    if trades.empty:
        return None
    s = cfg.sizing
    port = portfolio_sim(trades, s.capital, s.risk_pct, s.max_position_pct,
                         cfg.backtest.max_concurrent_positions, start, end, keep_taken=True)
    taken = trades.loc[port["taken_index"]].assign(_frac=port["taken_fraction"])
    taken = taken.assign(_d=pd.to_datetime(taken["exit_date"])).sort_values("_d")
    if len(taken) < 30:
        return None
    factors = 1 + taken["_frac"].to_numpy() * taken["ret_pct"].to_numpy() / 100
    rng = np.random.default_rng(seed)
    return {
        "version": MC_VERSION, "risk_pct": s.risk_pct,
        "max_position_pct": s.max_position_pct,
        "max_concurrent": cfg.backtest.max_concurrent_positions,
        "trades_taken": len(taken),
        "reshuffle": reshuffle(factors, runs, rng),
        "one_year": bootstrap_year(taken, factors, runs * 2, rng),
        "note": NOTE,
    }


def mc_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/backtests/mc")
    d.mkdir(parents=True, exist_ok=True)
    return d


def cached_monte_carlo(cfg: AppConfig, report: dict, trades: pd.DataFrame) -> dict | None:
    """Monte Carlo for one strategy report, cached on the report's cache key."""
    sz = cfg.sizing
    key = (f"{report['strategy']}_{report.get('cache_key', 'x')}_v{MC_VERSION}_"
           f"{sz.risk_pct}_{sz.max_position_pct}_{cfg.backtest.max_concurrent_positions}_"
           f"{cfg.ml.monte_carlo_runs}")
    p = mc_dir(cfg) / f"{report['strategy']}.json"
    if p.exists():
        try:
            old = json.loads(p.read_text())
            if old.get("key") == key:
                return old["result"]
        except (ValueError, KeyError):
            pass
    res = monte_carlo(trades, cfg, pd.Timestamp(report["start"]), pd.Timestamp(report["end"]),
                      runs=cfg.ml.monte_carlo_runs)
    p.write_text(json.dumps({"key": key, "result": res}, default=str))
    return res
