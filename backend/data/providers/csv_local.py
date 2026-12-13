"""Offline provider reading <csv_dir>/<SYMBOL>.csv (date,open,high,low,close,[adj_close],volume).

Useful for tests, demos without internet, or importing data exported from a broker.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd

from backend.data.providers.base import DataProvider, FetchResult


class CSVLocalProvider(DataProvider):
    name = "csv_local"

    def __init__(self, csv_dir: str | Path) -> None:
        self.csv_dir = Path(csv_dir)

    def _path(self, symbol: str) -> Path:
        return self.csv_dir / f"{symbol.replace('^', 'IDX_')}.csv"

    def fetch_daily(
        self, symbols: list[str], start: dt.date, end: dt.date | None = None
    ) -> FetchResult:
        result = FetchResult()
        for sym in symbols:
            path = self._path(sym)
            if not path.exists():
                result.errors[sym] = f"file not found: {path.name}"
                continue
            df = pd.read_csv(path, parse_dates=["date"]).set_index("date")
            df.columns = [c.lower().replace(" ", "_") for c in df.columns]
            if "adj_close" not in df.columns:
                df["adj_close"] = df["close"]
            df = df.loc[pd.Timestamp(start) : pd.Timestamp(end) if end else None]
            if df.empty:
                result.errors[sym] = "no rows in requested range"
                continue
            result.data[sym] = df
        return result
