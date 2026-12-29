"""Run strategies over a universe for one date and attach position sizing.

    python -m backend.strategies.runner [--strategy darvas_box] [--universe nifty500]
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
from dataclasses import dataclass

import pandas as pd

from backend import indicators as ind
from backend.core.config import AppConfig, get_config
from backend.data.store import PriceStore
from backend.sizing import size_position
from backend.strategies.base import ScanContext, Signal, Strategy
from backend.strategies.common import frame
from backend.strategies.filters import passes_global_filters, window_has_anomaly
from backend.strategies.registry import load_strategies

log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    signal: Signal
    name: str | None
    sector: str | None
    close: float
    sizing: dict

    def to_dict(self) -> dict:
        return {**self.signal.to_dict(), "name": self.name, "sector": self.sector,
                "close": self.close, "sizing": self.sizing}


def scan_universe(
    store: PriceStore,
    cfg: AppConfig,
    strategies: list[Strategy] | None = None,
    universe: str | None = None,
    as_of: dt.date | None = None,
) -> list[ScanResult]:
    strategies = strategies if strategies is not None else load_strategies(cfg.strategies)
    strategies = [s for s in strategies if s.market == "cash"]
    universe = universe or cfg.data.universe
    symbols = store.get_symbols(universe)
    info = store.symbol_info(symbols)
    bench = store.load(cfg.data.index_symbol, end=as_of)["close"]
    anomalies = store.load_anomalies()
    jumps = anomalies[anomalies["kind"] == "jump"] if len(anomalies) else anomalies
    by_sym = {s: tuple(pd.to_datetime(g["date"])) for s, g in jumps.groupby("symbol")} \
        if len(jumps) else {}

    # only symbols with a bar on the latest session are scanned
    frames = {s: d for s, d in store.load_many(symbols, end=as_of).items() if len(d)}
    last_session = latest_session(frames)
    data = {s: d for s, d in frames.items() if d.index[-1] == last_session and len(bench)}
    rank3, rank6 = rs_ranks(data, bench)
    results: list[ScanResult] = []
    for sym, df in data.items():
        universes = info.loc[sym, "universes"] if sym in info.index else ""
        ctx = ScanContext(
            symbol=sym,
            bench_close=bench,
            sector=info.loc[sym, "industry"] if sym in info.index else None,
            anomaly_dates=by_sym.get(sym, ()),
            universes=tuple((universes or "").split(",")),
            rs_rank_3m=_num(rank3.get(sym)),
            rs_rank_6m=_num(rank6.get(sym)),
        )
        ok, _ = passes_global_filters(df, ctx, cfg.filters)
        if not ok:
            continue
        df = frame(df)  # shared indicator columns, computed once per stock
        for strat in strategies:
            if len(df) < strat.min_bars or window_has_anomaly(df, ctx, strat.lookback_bars):
                continue
            try:
                sig = strat.scan(df, ctx)
            except Exception:
                log.exception("%s failed on %s", strat.key, sym)
                continue
            if sig is None:
                continue
            size = size_position(sig.entry_trigger, sig.stop, cfg.sizing, sig.target1, sig.target2)
            results.append(
                ScanResult(
                    signal=sig,
                    name=info.loc[sym, "name"] if sym in info.index else None,
                    sector=ctx.sector,
                    close=round(float(df["close"].iloc[-1]), 2),
                    sizing=size.to_dict(),
                )
            )
    return results


def latest_session(frames: dict[str, pd.DataFrame]) -> pd.Timestamp | None:
    """The session most stocks end on. Not the index's last day: Yahoo sometimes has no index
    bar for a day that every stock has, and the scan would then match nothing."""
    if not frames:
        return None
    return pd.Series([d.index[-1] for d in frames.values()]).mode().iloc[-1]


def rs_ranks(data: dict[str, pd.DataFrame], bench: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Percentile rank (0-100) of each stock's 63/126-day return vs the benchmark, as of the
    last bar of each frame (all frames end on the same session)."""
    rs3, rs6 = {}, {}
    for sym, df in data.items():
        c = df["close"].iloc[-130:]
        b = bench.loc[: df.index[-1]]
        rs3[sym] = ind.relative_strength(c, b, 63).iloc[-1]
        rs6[sym] = ind.relative_strength(c, b, 126).iloc[-1]
    return (ind.percentile_rank(pd.Series(rs3, dtype=float).dropna()).round(0),
            ind.percentile_rank(pd.Series(rs6, dtype=float).dropna()).round(0))


def _num(v) -> float | None:
    return None if v is None or pd.isna(v) else float(v)


def main(argv: list[str] | None = None) -> int:
    from backend.core.db import get_engine
    from backend.core.logging import setup_logging

    ap = argparse.ArgumentParser(prog="backend.strategies.runner")
    ap.add_argument("--strategy", help="strategy key, default: all")
    ap.add_argument("--universe")
    args = ap.parse_args(argv)
    setup_logging()
    cfg = get_config()
    strats = load_strategies(cfg.strategies)
    if args.strategy:
        strats = [s for s in strats if s.key == args.strategy]
        if not strats:
            print(f"unknown strategy {args.strategy!r}")
            return 2
    res = scan_universe(PriceStore(get_engine()), cfg, strats, args.universe)
    for r in sorted(res, key=lambda r: (r.signal.strategy, r.signal.ticker)):
        s, z = r.signal, r.sizing
        print(f"{s.date} {s.strategy:18} {s.ticker:12} close {r.close:>9.2f}  "
              f"entry {s.entry_trigger:>9.2f}  stop {s.stop:>9.2f}  "
              f"T1 {s.target1 if s.target1 is not None else float('nan'):>9.2f}  "
              f"qty {z['qty']:>5}  risk ₹{z['risk_amount']:>8.0f}")
    print(f"{len(res)} signals")
    return 0


if __name__ == "__main__":
    sys.exit(main())
