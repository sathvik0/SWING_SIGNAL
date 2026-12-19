"""Load and pre-compute everything a backtest needs, once, for all strategies."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

import pandas as pd

from backend import indicators as ind
from backend.core.config import AppConfig
from backend.data.store import PriceStore
from backend.strategies.common import frame

log = logging.getLogger(__name__)


@dataclass
class BacktestData:
    frames: dict[str, pd.DataFrame]  # OHLCV + common.frame columns + filter_ok
    bench: pd.Series  # Nifty 50 close
    market_bull: pd.Series  # bench close > its 200-day average (index = bench dates)
    rs3: pd.DataFrame  # dates x symbols, cross-sectional percentile 0-100
    rs6: pd.DataFrame
    info: pd.DataFrame  # symbol -> name, industry, universes
    anomalies: dict[str, tuple[pd.Timestamp, ...]] = field(default_factory=dict)
    universe: str = "nifty500"

    @property
    def last_date(self) -> pd.Timestamp:
        return self.bench.index[-1]


def market_bull(bench: pd.Series) -> pd.Series:
    """Same rule as ScanContext.market_above_200dma, for every day (False before 200 bars)."""
    sma = bench.rolling(200).mean()
    return (bench > sma) & sma.notna()


def load_backtest_data(
    store: PriceStore, cfg: AppConfig, universe: str | None = None,
    symbols: list[str] | None = None, end: dt.date | None = None,
) -> BacktestData:
    universe = universe or cfg.data.universe
    symbols = symbols or store.get_symbols(universe)
    info = store.symbol_info(symbols)
    bench = store.load(cfg.data.index_symbol, end=end)["close"]
    raw = store.load_many(symbols, end=end)
    fc = cfg.filters
    frames: dict[str, pd.DataFrame] = {}
    rs3, rs6 = {}, {}
    for sym, df in raw.items():
        if len(df) < 60:
            continue
        f = frame(df)
        to = ind.turnover_avg(f["close"], f["volume"], fc.turnover_lookback)
        f["filter_ok"] = (f["close"] >= fc.min_price) & (to >= fc.min_avg_turnover_cr * 1e7)
        frames[sym] = f
        rs3[sym] = ind.relative_strength(f["close"], bench, 63)
        rs6[sym] = ind.relative_strength(f["close"], bench, 126)
    r3 = pd.DataFrame(rs3).rank(axis=1, pct=True).mul(100).round(0)
    r6 = pd.DataFrame(rs6).rank(axis=1, pct=True).mul(100).round(0)
    an = store.load_anomalies()
    jumps = an[an["kind"] == "jump"] if len(an) else an
    anomalies = ({s: tuple(pd.to_datetime(g["date"])) for s, g in jumps.groupby("symbol")}
                 if len(jumps) else {})
    log.info("backtest data: %d symbols, %s .. %s", len(frames),
             bench.index[0].date() if len(bench) else None,
             bench.index[-1].date() if len(bench) else None)
    return BacktestData(frames=frames, bench=bench, market_bull=market_bull(bench),
                        rs3=r3, rs6=r6, info=info, anomalies=anomalies, universe=universe)
