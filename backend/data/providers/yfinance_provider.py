"""Yahoo Finance provider (unofficial; best effort). NSE equities use the ".NS" suffix."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable

import pandas as pd

from backend.data.providers.base import OHLCV_COLUMNS, DataProvider, FetchResult
from backend.data.ratelimit import TokenBucket

log = logging.getLogger(__name__)

_YF_COLUMNS = {
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Adj Close": "adj_close",
    "Volume": "volume",
}


def to_yahoo(symbol: str) -> str:
    return symbol if symbol.startswith("^") or "." in symbol else f"{symbol}.NS"


def from_yahoo(ticker: str) -> str:
    return ticker.removesuffix(".NS")


def split_frame(raw: pd.DataFrame, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Split a yf.download(group_by='ticker') frame into one frame per ticker."""
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    if isinstance(raw.columns, pd.MultiIndex):
        level0 = set(raw.columns.get_level_values(0))
        for t in tickers:
            if t in level0:
                out[t] = raw[t]
    elif len(tickers) == 1:
        out[tickers[0]] = raw
    return out


def normalise(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Rename Yahoo columns, drop all-NaN rows; return (ohlcv, split events)."""
    df = frame.rename(columns=_YF_COLUMNS)
    splits = pd.Series(dtype="float64")
    if "Stock Splits" in df.columns:
        s = df["Stock Splits"].fillna(0)
        splits = s[s != 0]
    if "adj_close" not in df.columns and "close" in df.columns:
        df["adj_close"] = df["close"]
    df = df[[c for c in OHLCV_COLUMNS if c in df.columns]].dropna(how="all")
    return df, splits


class YFinanceProvider(DataProvider):
    name = "yfinance"

    def __init__(
        self,
        requests_per_second: float = 2.0,
        batch_size: int = 50,
        max_retries: int = 4,
        backoff_base: float = 2.0,
        downloader: Callable[..., pd.DataFrame] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bucket = TokenBucket(requests_per_second, sleep=sleep)
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._sleep = sleep
        self._download = downloader or self._yf_download

    @staticmethod
    def _yf_download(**kwargs) -> pd.DataFrame:
        import yfinance as yf

        return yf.download(**kwargs)

    def fetch_daily(
        self, symbols: list[str], start: dt.date, end: dt.date | None = None
    ) -> FetchResult:
        result = FetchResult()
        end = end or dt.date.today()
        for i in range(0, len(symbols), self.batch_size):
            batch = symbols[i : i + self.batch_size]
            result.merge(self._fetch_batch(batch, start, end))
        return result

    def _fetch_batch(self, symbols: list[str], start: dt.date, end: dt.date) -> FetchResult:
        tickers = [to_yahoo(s) for s in symbols]
        result = FetchResult()
        last_err = "unknown error"
        for attempt in range(self.max_retries + 1):
            self.bucket.acquire()
            try:
                raw = self._download(
                    tickers=tickers,
                    start=start.isoformat(),
                    end=(end + dt.timedelta(days=1)).isoformat(),  # yahoo end is exclusive
                    interval="1d",
                    auto_adjust=False,
                    actions=True,
                    group_by="ticker",
                    threads=True,
                    progress=False,
                )
                frames = split_frame(raw, tickers)
                break
            except Exception as exc:  # network, rate limit, JSON decode...
                last_err = f"{type(exc).__name__}: {exc}"
                wait = self.backoff_base**attempt
                log.warning(
                    "download failed (attempt %d/%d, %d tickers): %s; retrying in %.0fs",
                    attempt + 1, self.max_retries + 1, len(tickers), last_err, wait,
                )
                self._sleep(wait)
        else:
            for s in symbols:
                result.errors[s] = f"download failed after retries: {last_err}"
            return result

        for sym, ticker in zip(symbols, tickers, strict=True):
            frame = frames.get(ticker)
            if frame is None:
                result.errors[sym] = "no data returned (delisted or invalid symbol?)"
                continue
            df, splits = normalise(frame)
            if df.empty or df["close"].isna().all():
                result.errors[sym] = "no data returned (delisted or invalid symbol?)"
                continue
            result.data[sym] = df
            if not splits.empty:
                result.splits[sym] = splits
        return result
