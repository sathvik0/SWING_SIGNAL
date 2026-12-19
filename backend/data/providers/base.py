"""DataProvider interface. Implement this to plug in Kite Connect, Upstox, etc."""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import pandas as pd

OHLCV_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume"]


@dataclass
class FetchResult:
    """Output of a provider call.

    data:   NSE symbol -> DataFrame indexed by tz-naive DatetimeIndex (one row per
            trading day) with OHLCV_COLUMNS. Prices split/bonus-adjusted.
    errors: NSE symbol -> human-readable reason (symbol absent from `data`).
    splits: NSE symbol -> Series of split/bonus ratios on their ex-dates, if any
            occurred inside the requested window (used to trigger a history re-sync).
    """

    data: dict[str, pd.DataFrame] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    splits: dict[str, pd.Series] = field(default_factory=dict)

    def merge(self, other: FetchResult) -> None:
        self.data.update(other.data)
        self.splits.update(other.splits)
        for sym, err in other.errors.items():
            if sym not in self.data:
                self.errors[sym] = err
        for sym in other.data:
            self.errors.pop(sym, None)


class DataProvider(ABC):
    """Daily bar source. Symbols are plain NSE symbols ("RELIANCE") or indices ("^NSEI")."""

    name: str = "base"

    @abstractmethod
    def fetch_daily(
        self, symbols: list[str], start: dt.date, end: dt.date | None = None
    ) -> FetchResult:
        """Fetch daily bars for [start, end] inclusive (end defaults to today)."""


def empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=OHLCV_COLUMNS, index=pd.DatetimeIndex([], name="date"))
