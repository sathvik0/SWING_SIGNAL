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

from backend.core.config import AppConfig, get_config
from backend.data.store import PriceStore
from backend.sizing import size_position
from backend.strategies.base import ScanContext, Signal, Strategy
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
    universe = universe or cfg.data.universe
    symbols = store.get_symbols(universe)
    info = store.symbol_info(symbols)
    bench = store.load(cfg.data.index_symbol, end=as_of)["close"]
    anomalies = store.load_anomalies()
    jumps = anomalies[anomalies["kind"] == "jump"] if len(anomalies) else anomalies
    by_sym = {s: tuple(pd.to_datetime(g["date"])) for s, g in jumps.groupby("symbol")} \
        if len(jumps) else {}

    # only symbols with a bar on the latest session are scanned
    last_session = bench.index[-1] if len(bench) else None
    data = store.load_many(symbols, end=as_of)
    results: list[ScanResult] = []
    for sym, df in data.items():
        if last_session is None or df.index[-1] != last_session:
            continue
        ctx = ScanContext(
            symbol=sym,
            bench_close=bench,
            sector=info.loc[sym, "industry"] if sym in info.index else None,
            anomaly_dates=by_sym.get(sym, ()),
        )
        ok, _ = passes_global_filters(df, ctx, cfg.filters)
        if not ok:
            continue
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
    for r in sorted(res, key=lambda r: r.signal.features.get("pct_to_trigger", 0)):
        s, z = r.signal, r.sizing
        print(f"{s.date} {s.strategy:12} {s.ticker:12} close {r.close:>9.2f}  "
              f"entry {s.entry_trigger:>9.2f}  stop {s.stop:>9.2f}  T1 {s.target1:>9.2f}  "
              f"qty {z['qty']:>5}  risk ₹{z['risk_amount']:>8.0f}")
    print(f"{len(res)} signals")
    return 0


if __name__ == "__main__":
    sys.exit(main())
