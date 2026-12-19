"""Trade statistics and a portfolio-level simulation (max concurrent positions)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


def trade_stats(trades: pd.DataFrame, years: float | None = None) -> dict[str, Any]:
    """Per-trade statistics (each trade equally weighted, net of costs)."""
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    ret, r = trades["ret_pct"], trades["r"]
    wins, losses = ret[ret > 0], ret[ret <= 0]
    gross_win, gross_loss = wins.sum(), -losses.sum()
    out = {
        "trades": int(n),
        "trades_per_year": round(n / years, 1) if years else None,
        "win_rate": round(len(wins) / n * 100, 1),
        "avg_win_pct": _r(wins.mean()),
        "avg_loss_pct": _r(losses.mean()),
        "largest_loss_pct": _r(ret.min()),
        "largest_win_pct": _r(ret.max()),
        "avg_r": _r(r.mean()),
        "expectancy_pct": _r(ret.mean()),
        "expectancy_r": _r(r.mean()),
        "profit_factor": _r(gross_win / gross_loss) if gross_loss > 0 else None,
        "avg_hold_days": _r(trades["hold_days"].mean(), 1),
        "t1_hit_rate": round(trades["hit_t1"].mean() * 100, 1),
    }
    return out


def portfolio_sim(
    trades: pd.DataFrame, capital: float, risk_pct: float, max_position_pct: float,
    max_concurrent: int, start: pd.Timestamp, end: pd.Timestamp, keep_taken: bool = False,
) -> dict[str, Any]:
    """Take trades in entry order (ties: higher 6M RS rank first) while fewer than
    `max_concurrent` are open and cash allows; size by risk on current (realised) equity,
    capped at `max_position_pct` of equity. Returns the realised equity curve, CAGR, max DD."""
    if trades.empty:
        return {"cagr_pct": None, "max_drawdown_pct": None, "final_equity": capital,
                "taken": 0, "skipped": 0, "equity_curve": []}
    t = trades.assign(
        e_dt=pd.to_datetime(trades["entry_date"]), x_dt=pd.to_datetime(trades["exit_date"]),
        rs_key=trades["rs6"].fillna(-1),
    ).sort_values(["e_dt", "rs_key", "symbol"], ascending=[True, False, True])
    equity, cash = capital, capital
    open_pos: list[tuple[pd.Timestamp, float, float]] = []  # (exit date, cost, pnl)
    curve = [(start, capital)]
    taken = skipped = 0
    taken_idx: list = []
    taken_frac: list = []  # position size as a fraction of equity at entry

    def close_until(day: pd.Timestamp, inclusive: bool) -> None:
        nonlocal equity, cash, open_pos
        keep = []
        for x, cost, pnl in sorted(open_pos):
            if x < day or (inclusive and x <= day):
                equity += pnl
                cash += cost + pnl
                curve.append((x, equity))
            else:
                keep.append((x, cost, pnl))
        open_pos = keep

    for row in t.itertuples(index=True):
        close_until(row.e_dt, inclusive=False)  # exits before today's entries free slots
        if len(open_pos) >= max_concurrent or row.risk <= 0:
            skipped += 1
            continue
        qty = min(equity * risk_pct / 100 / row.risk, equity * max_position_pct / 100 / row.entry)
        qty = math.floor(min(qty, cash / row.entry))
        if qty < 1:
            skipped += 1
            continue
        cost = qty * row.entry
        cash -= cost
        open_pos.append((row.x_dt, cost, cost * row.ret_pct / 100))
        taken += 1
        if keep_taken:
            taken_idx.append(row.Index)
            taken_frac.append(cost / equity)
    close_until(pd.Timestamp.max, inclusive=True)
    eq = pd.Series([v for _, v in curve], index=pd.DatetimeIndex([d for d, _ in curve]))
    eq = eq.groupby(level=0).last().sort_index()
    peak = eq.cummax()
    dd = (eq / peak - 1).min() * 100
    yrs = max((end - start).days / 365.25, 1e-9)
    final = float(eq.iloc[-1])
    cagr = ((final / capital) ** (1 / yrs) - 1) * 100 if final > 0 else -100.0
    out = {
        "cagr_pct": _r(cagr), "max_drawdown_pct": _r(dd), "final_equity": round(final),
        "taken": taken, "skipped": skipped, "equity_curve": _downsample(eq, 300),
    }
    if keep_taken:
        out["taken_index"] = taken_idx
        out["taken_fraction"] = taken_frac
    return out


def group_stats(trades: pd.DataFrame, by: pd.Series) -> dict[str, dict]:
    out = {}
    for key, g in trades.groupby(by):
        s = trade_stats(g)
        out[str(key)] = {k: s.get(k) for k in ("trades", "win_rate", "expectancy_pct",
                                               "expectancy_r", "profit_factor", "avg_hold_days")}
    return out


def _downsample(eq: pd.Series, n: int) -> list[list]:
    if len(eq) > n:
        pos = np.unique(np.linspace(0, len(eq) - 1, n).round().astype(int))
        eq = eq.iloc[pos]
    return [[d.date().isoformat(), round(float(v))] for d, v in eq.items()]


def _r(v, nd: int = 2):
    return None if v is None or pd.isna(v) or (isinstance(v, float) and math.isinf(v)) \
        else round(float(v), nd)
