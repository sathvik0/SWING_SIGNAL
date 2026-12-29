"""One table per F&O stock for the futures strategies, their scan and their backtest.

Prices, volume, open interest and delivery all come from NSE's files, not Yahoo, so stocks
that were later delisted, merged or renamed are included.
"""

from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend import indicators as ind
from backend.core.config import AppConfig, FuturesConfig
from backend.data.fno_store import FnoStore
from backend.strategies.common import frame

FUT_COLS = ("open", "high", "low", "close", "contracts", "lot")


@dataclass
class Contracts:
    """A stock's futures as arrays [day, contract month], on today's share basis: price per
    today's share, lot in today's shares. NaN = no such contract that day; open, high and low
    are also NaN when it did not trade."""

    expiry: np.ndarray  # datetime64
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    contracts: np.ndarray
    lot: np.ndarray


@dataclass
class FnoStock:
    symbol: str
    f: pd.DataFrame
    fut: Contracts
    events: list[pd.Timestamp] = field(default_factory=list)  # demergers, rights issues


def contracts_of(raw: pd.DataFrame, index: pd.DatetimeIndex, scale: np.ndarray) -> Contracts:
    """`raw` = FnoStore.futures; `scale` = today's shares per share on each day of index."""
    raw = raw[raw["date"].isin(index)]
    month = raw["expiry"].dt.to_period("M")  # NSE can move an expiry date, never the month
    months = sorted(month.unique())
    i = index.get_indexer(raw["date"])
    k = pd.Index(months).get_indexer(month)
    shape = (len(index), len(months))
    out = {}
    for c in FUT_COLS:
        a = np.full(shape, np.nan)
        a[i, k] = pd.to_numeric(raw[c], errors="coerce").to_numpy(dtype=float)
        out[c] = a
    traded = out["contracts"] > 0
    for c in ("open", "high", "low", "close"):
        bad = ~(out[c] > 0) | (~traded if c != "close" else False)
        out[c] = np.where(bad, np.nan, out[c]) / scale[:, None]
    out["lot"] = out["lot"] * scale[:, None]
    exp = np.full(shape, np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    exp[i, k] = raw["expiry"].to_numpy(dtype="datetime64[ns]")
    return Contracts(expiry=exp, **out)


def build_stock(fs: FnoStore, symbol: str, cfg: AppConfig, end: pd.Timestamp | None = None,
                ) -> FnoStock | None:
    """`end`: nothing after this day is kept, whatever is in the database."""
    splits = fs.split_factors(symbol)
    raw = fs.futures(symbol)
    f = fs.cash(symbol, splits=splits)
    if end is not None:
        raw, f = raw[raw["date"] <= end], f[f.index <= end]
    if raw.empty or len(f) < 30:
        return None
    f = f.dropna(subset=["open", "high", "low", "close"])
    oi = fs.open_interest(symbol, raw, splits)
    f["oi"], f["oi_chg_pct"] = oi["oi"].reindex(f.index), oi["oi_chg_pct"].reindex(f.index)
    f["deliv_pct"] = fs.delivery(symbol).reindex(f.index)
    f["vol_x"] = ind.vs_prior_avg(f["volume"], 20)
    f["deliv_x"] = ind.vs_prior_avg(f["deliv_pct"], 20)
    f = frame(f)
    f["turnover_cr"] = f["turnover"].rolling(20, min_periods=20).mean() / 1e7
    f["member"] = f.index.isin(raw["date"].unique())
    f["banned"] = f.index.isin(fs.ban_days(symbol))
    f["results_in"] = sessions_to_results(fs.results_dates(symbol), f.index)
    fut = contracts_of(raw, f.index, fs._scale(f.index, splits))
    return FnoStock(symbol, f, fut, [pd.Timestamp(e) for e in fs.value_events(symbol)])


def sessions_to_results(meetings: pd.DataFrame, index: pd.DatetimeIndex) -> np.ndarray:
    """Trading days to the nearest results date either side, counting only meetings already
    announced on that day. NaN = none known within 30 days."""
    out = np.full(len(index), np.nan)
    if meetings.empty:
        return out
    days = index.to_numpy().astype("datetime64[D]")
    for m, a in zip(meetings["meeting_date"], meetings["announced"], strict=True):
        m, a = np.datetime64(m, "D"), np.datetime64(a, "D")
        near = (days >= a) & (np.abs((days - m).astype(int)) <= 30)
        if near.any():
            gap = np.abs(np.busday_count(days[near], m))
            out[near] = np.fmin(out[near], gap)
    return out


def allowed(f: pd.DataFrame, c: FuturesConfig) -> pd.Series:
    """Filters that hold for both directions, known at each day's close. The ban list and
    the Nifty filter are applied by the caller."""
    ok = f["member"] & (f["turnover_cr"] >= c.min_avg_turnover_cr)
    if c.skip_results_days:
        ok &= ~(f["results_in"] <= c.skip_results_days)
    return ok


_CFG: AppConfig | None = None
_FS: FnoStore | None = None


def _init(url: str, cfg: AppConfig) -> None:
    from backend.core.db import make_engine

    global _CFG, _FS
    _CFG, _FS = cfg, FnoStore(make_engine(url))


def _one(job: tuple[str, pd.Timestamp | None]) -> FnoStock | None:
    return build_stock(_FS, job[0], _CFG, job[1])


def load_stocks(engine, cfg: AppConfig, symbols: list[str] | None = None,
                end: pd.Timestamp | None = None, workers: int = 4) -> dict[str, FnoStock]:
    """Frames for `symbols` (default: every stock that was ever in F&O)."""
    fs = FnoStore(engine)
    symbols = symbols if symbols is not None else fs.all_symbols()
    jobs = [(s, end) for s in symbols]
    url = engine.url.render_as_string(hide_password=False)
    if workers > 1 and len(jobs) > 8 and ":memory:" not in url:
        with mp.get_context("spawn").Pool(workers, _init, (url, cfg)) as pool:
            res = pool.map(_one, jobs, chunksize=8)
    else:
        res = [build_stock(fs, s, cfg, end) for s, end in jobs]
    return {s.symbol: s for s in res if s is not None}
