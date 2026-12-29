"""Signal generation and trade simulation, one stock and one strategy at a time.

No lookahead:
  * `Strategy.scan` gets bars up to the signal day T only (a prefix of the frame), and a
    ScanContext truncated to T. `candidates()` is only a causal pre-filter.
  * Orders are filled from T+1 (except entry_type "close": filled at T's close, which is
    the price the signal was computed on).

Fills (per share, before costs):
  * "stop" entry: T+1 open if it gaps above the trigger, else the trigger if T+1's high
    reaches it, else the order lapses.
  * "open" entry: T+1 open.  "close" entry: T's close.
  * Stop: the open if it gaps through, else the stop price. Same bar as a target: the stop
    is assumed to come first. On a buy-stop entry day only the stop is checked (the order
    of the day's high and low is unknown).
  * Targets: the target, or the open if it gaps above.
  * Close-based exits (rule exits, 20 EMA trail) fill at the next open; time stops at the
    close of the last allowed day.
Costs: slippage (bps) against every fill, plus a round-trip cost % on the position.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from backend.strategies.base import ExitPlan, ScanContext, SeriesContext, Signal, Strategy


@dataclass
class SimConfig:
    round_trip_cost_pct: float = 0.2
    slippage_bps: float = 5.0
    with_stops: bool = True  # False: ignore the (disaster) stop; used for mean reversion
    start: pd.Timestamp | None = None  # first allowed signal date
    end: pd.Timestamp | None = None  # last allowed signal date
    overlap: bool = False  # True: every signal on its own (confirm.py picks among them later)


@dataclass
class Trade:
    symbol: str
    strategy: str
    signal_date: str
    entry_date: str
    exit_date: str
    entry: float  # fill incl. slippage
    exit: float  # average exit incl. slippage
    stop: float  # initial stop
    target1: float | None
    target2: float | None
    risk: float  # entry - initial stop, per share
    ret_pct: float  # net of costs
    r: float  # net R multiple
    hold_days: int
    exit_reason: str
    hit_t1: bool  # target 1 touched before the stop (trend / darvas)
    win: bool
    regime: str | None
    sector: str | None
    rs6: float | None
    features: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def simulate(
    f: pd.DataFrame, i: int, sig: Signal, plan: ExitPlan, strat: Strategy,
    exit_sig: np.ndarray | None, cfg: SimConfig,
) -> tuple[int, dict] | None:
    """Simulate one signal on day index i. Returns (exit index, trade fields) or None if
    the entry never filled."""
    o, h, lo, c = (f[k].to_numpy() for k in ("open", "high", "low", "close"))
    ema20 = f["ema20"].to_numpy()
    n = len(c)
    trig = sig.entry_trigger
    if sig.entry_type == "close":
        j0, first, fill = i, i + 1, float(c[i])
    else:
        j0 = first = i + 1
        if j0 >= n:
            return None
        if sig.entry_type == "open":
            fill = float(o[j0])
        elif o[j0] >= trig:
            fill = float(o[j0])
        elif h[j0] >= trig:
            fill = float(trig)
        else:
            return None
    slip = cfg.slippage_bps / 1e4
    entry = fill * (1 + slip)
    use_stop = cfg.with_stops or sig.category == "trend"
    stop = sig.stop if use_stop else -math.inf
    risk = fill - sig.stop
    if risk <= 0:
        risk = trig - sig.stop
    t1, t2 = sig.target1, sig.target2
    rem, proceeds = 1.0, 0.0
    partial_done = hit_t1 = False
    pending: str | None = None
    reason, j_exit = "open_at_end", n - 1
    raised = False

    def sell(frac: float, px: float) -> None:
        nonlocal rem, proceeds
        proceeds += frac * px * (1 - slip)
        rem -= frac

    # a fill at/below the stop (open entry gapping through it): out at the fill
    if use_stop and fill <= stop:
        sell(rem, fill)
        reason, j_exit = "stop", j0
        first = n  # skip the loop
    for j in range(first, n):
        if pending:
            sell(rem, float(o[j]))
            reason, j_exit = pending, j
            break
        if o[j] <= stop:
            sell(rem, float(o[j]))
            reason, j_exit = ("trail_stop" if raised else "stop"), j
            break
        if lo[j] <= stop:
            sell(rem, float(stop))
            reason, j_exit = ("trail_stop" if raised else "stop"), j
            break
        if not (sig.entry_type == "stop" and j == j0):
            if plan.limit_target and t1 is not None and h[j] >= t1:
                sell(rem, max(float(o[j]), t1))
                hit_t1 = True
                reason, j_exit = "target", j
                break
            if plan.target1_r and t1 is not None and not partial_done and h[j] >= t1:
                sell(rem * plan.partial_pct / 100, max(float(o[j]), t1))
                partial_done = hit_t1 = True
            if plan.target2_r and t2 is not None and h[j] >= t2:
                sell(rem, max(float(o[j]), t2))
                reason, j_exit = "target2", j
                break
        held = j - j0 + (0 if sig.entry_type == "close" else 1)
        if exit_sig is not None and exit_sig[j]:
            pending = "rule"
        elif plan.trail == "ema20" and partial_done and c[j] < ema20[j]:
            pending = "trail_ema20"
        if plan.time_stop_days and held >= plan.time_stop_days and not pending:
            sell(rem, float(c[j]))
            reason, j_exit = "time", j
            break
        if plan.trail and plan.trail not in ("ema20",) and use_stop:
            new = strat.trail_stop(f.iloc[: j + 1], stop, fill)
            if new is not None and new > stop:
                stop, raised = new, True
    if rem > 1e-9:  # still open at the end of the data: mark at the last close
        sell(rem, float(c[n - 1]))
        reason, j_exit = "open_at_end", n - 1
    gross = proceeds / entry - 1
    ret = gross - cfg.round_trip_cost_pct / 100
    hold = j_exit - j0 + (0 if sig.entry_type == "close" else 1)
    return j_exit, {
        "entry": round(entry, 4), "exit": round(proceeds, 4),
        "risk": round(risk, 4), "ret_pct": round(ret * 100, 4),
        "r": round(ret * entry / risk, 4) if risk > 0 else 0.0,
        "hold_days": int(max(hold, 0)), "exit_reason": reason, "hit_t1": hit_t1,
        "win": ret > 0, "entry_idx": j0, "exit_idx": j_exit,
    }


def run_symbol(
    sym: str, f: pd.DataFrame, strat: Strategy, sctx: SeriesContext, bench: pd.Series,
    sector: str | None, anomalies: tuple[pd.Timestamp, ...], cfg: SimConfig,
) -> list[Trade]:
    """Walk one stock through history: scan candidate days, simulate each fill, and keep
    at most one open trade per strategy and stock."""
    if len(f) < strat.min_bars:
        return []
    cand = strat.candidates(f, sctx)
    mask = f["filter_ok"].to_numpy().copy() if "filter_ok" in f else np.ones(len(f), bool)
    if cand is not None:
        mask &= cand.fillna(False).to_numpy(dtype=bool)
    mask[: strat.min_bars - 1] = False
    idx = f.index
    if cfg.start is not None:
        mask &= idx >= cfg.start
    if cfg.end is not None:
        mask &= idx <= cfg.end
    days = np.flatnonzero(mask)
    if not len(days):
        return []
    ex = strat.exit_signal(f)
    exit_sig = ex.fillna(False).to_numpy(dtype=bool) if ex is not None else None
    plan = strat.exit_plan()
    an = np.array(sorted(anomalies), dtype="datetime64[ns]") if anomalies else None
    trades: list[Trade] = []
    busy_until = -1
    rs3, rs6 = sctx.rs_rank_3m.to_numpy(), sctx.rs_rank_6m.to_numpy()
    bull = sctx.market_bull.to_numpy()
    for i in days:
        if i <= busy_until:
            continue
        d = idx[i]
        if an is not None:  # anomaly inside the strategy's lookback window
            lb = idx[max(0, i - strat.lookback_bars + 1)]
            if ((an >= lb.to_datetime64()) & (an <= d.to_datetime64())).any():
                continue
        ctx = ScanContext(
            symbol=sym, bench_close=bench.loc[:d], sector=sector, anomaly_dates=anomalies,
            universes=sctx.universes, rs_rank_3m=_nan_none(rs3[i]), rs_rank_6m=_nan_none(rs6[i]),
        )
        try:
            sig = strat.scan(f.iloc[: i + 1], ctx)
        except Exception:  # a strategy bug on one bar must not kill the whole run
            continue
        if sig is None:
            continue
        res = simulate(f, i, sig, plan, strat, exit_sig, cfg)
        if res is None:
            continue
        j_exit, t = res
        if not cfg.overlap:
            busy_until = j_exit
        if an is not None and ((an > d.to_datetime64())
                               & (an <= idx[j_exit].to_datetime64())).any():
            if not cfg.overlap:
                continue  # trade spans a corporate-action jump: price path unreliable
            t["exit_reason"] = "jump"  # kept for its dates only
        trades.append(Trade(
            symbol=sym, strategy=strat.key, signal_date=d.date().isoformat(),
            entry_date=idx[t["entry_idx"]].date().isoformat(),
            exit_date=idx[t["exit_idx"]].date().isoformat(),
            entry=t["entry"], exit=t["exit"], stop=sig.stop, target1=sig.target1,
            target2=sig.target2, risk=t["risk"], ret_pct=t["ret_pct"], r=t["r"],
            hold_days=t["hold_days"], exit_reason=t["exit_reason"], hit_t1=t["hit_t1"],
            win=t["win"], regime="bull" if bull[i] else "bear", sector=sector,
            rs6=_nan_none(rs6[i]), features=_clean(sig.features),
        ))
    return trades


def _nan_none(v) -> float | None:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _clean(feat: dict) -> dict:
    out = {}
    for k, v in feat.items():
        if isinstance(v, (np.floating, np.integer)):
            v = v.item()
        if isinstance(v, float) and math.isnan(v):
            v = None
        out[k] = v
    return out
