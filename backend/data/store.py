"""OHLCV persistence. Works on SQLite and Postgres (dialect-specific upsert)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

import pandas as pd
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.dialects import postgresql, sqlite

from backend.core.models import Price, PriceAnomaly, Symbol
from backend.data.cleaning import CleanReport
from backend.data.providers.base import OHLCV_COLUMNS, empty_frame

_CHUNK = 500


def _insert(engine: Engine, table):
    if engine.dialect.name == "postgresql":
        return postgresql.insert(table)
    if engine.dialect.name == "sqlite":
        return sqlite.insert(table)
    raise NotImplementedError(f"upsert not implemented for {engine.dialect.name}")


class PriceStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ---------------------------------------------------------------- symbols
    def upsert_symbols(self, records: Iterable[dict]) -> int:
        """Insert or update symbol metadata. Only keys present in a record are updated."""
        n = 0
        with self.engine.begin() as conn:
            for rec in records:
                stmt = _insert(self.engine, Symbol.__table__).values(**rec)
                cols = {k: stmt.excluded[k] for k in rec if k != "symbol"}
                stmt = (
                    stmt.on_conflict_do_update(index_elements=["symbol"], set_=cols)
                    if cols
                    else stmt.on_conflict_do_nothing(index_elements=["symbol"])
                )
                conn.execute(stmt)
                n += 1
        return n

    def clear_universes_except(self, keep: list[str]) -> int:
        """Remove universe membership from equities not listed in `keep`."""
        with self.engine.begin() as conn:
            res = conn.execute(
                update(Symbol)
                .where(Symbol.kind == "equity", Symbol.symbol.not_in(keep), Symbol.universes != "")
                .values(universes="")
            )
        return res.rowcount

    def ensure_symbol(self, symbol: str, kind: str | None = None) -> None:
        kind = kind or ("index" if symbol.startswith("^") else "equity")
        self.upsert_symbols([{"symbol": symbol, "kind": kind}])

    def set_symbol_fields(self, symbol: str, **fields) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(Symbol).where(Symbol.symbol == symbol).values(**fields))

    def get_symbols(
        self,
        universe: str | None = None,
        active_only: bool = True,
        kind: str | None = "equity",
    ) -> list[str]:
        q = select(Symbol.symbol, Symbol.universes)
        if kind:
            q = q.where(Symbol.kind == kind)
        if active_only:
            q = q.where(Symbol.active.is_(True))
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(Symbol.symbol)).all()
        return [s for s, u in rows if not universe or universe in (u or "").split(",")]

    def symbol_info(self, symbols: Iterable[str] | None = None) -> pd.DataFrame:
        q = select(Symbol)
        if symbols is not None:
            q = q.where(Symbol.symbol.in_(list(symbols)))
        with self.engine.connect() as conn:
            df = pd.read_sql(q, conn)
        return df.set_index("symbol")

    # ----------------------------------------------------------------- prices
    @staticmethod
    def _rows(symbol: str, df: pd.DataFrame) -> list[dict]:
        frame = df[OHLCV_COLUMNS]
        return [
            {
                "symbol": symbol,
                "date": ts.date(),
                "open": float(r[0]),
                "high": float(r[1]),
                "low": float(r[2]),
                "close": float(r[3]),
                "adj_close": float(r[4]),
                "volume": int(r[5]),
            }
            for ts, r in zip(frame.index, frame.itertuples(index=False, name=None), strict=True)
        ]

    def upsert_prices(self, symbol: str, df: pd.DataFrame) -> int:
        """Insert or overwrite bars for the given dates. Idempotent."""
        if df.empty:
            return 0
        self.ensure_symbol(symbol)
        rows = self._rows(symbol, df)
        with self.engine.begin() as conn:
            for i in range(0, len(rows), _CHUNK):
                stmt = _insert(self.engine, Price.__table__).values(rows[i : i + _CHUNK])
                stmt = stmt.on_conflict_do_update(
                    index_elements=["symbol", "date"],
                    set_={c: stmt.excluded[c] for c in OHLCV_COLUMNS},
                )
                conn.execute(stmt)
        self._refresh_dates(symbol)
        return len(rows)

    def replace_prices(self, symbol: str, df: pd.DataFrame) -> int:
        """Atomically replace a symbol's full history (used after a split/bonus re-sync)."""
        self.ensure_symbol(symbol)
        rows = self._rows(symbol, df)
        with self.engine.begin() as conn:
            conn.execute(delete(Price).where(Price.symbol == symbol))
            for i in range(0, len(rows), _CHUNK):
                conn.execute(_insert(self.engine, Price.__table__).values(rows[i : i + _CHUNK]))
        self._refresh_dates(symbol)
        return len(rows)

    def _refresh_dates(self, symbol: str) -> None:
        with self.engine.begin() as conn:
            first, last = conn.execute(
                select(func.min(Price.date), func.max(Price.date)).where(Price.symbol == symbol)
            ).one()
            conn.execute(
                update(Symbol)
                .where(Symbol.symbol == symbol)
                .values(first_date=first, last_date=last)
            )

    def last_dates(self, symbols: Iterable[str]) -> dict[str, dt.date | None]:
        symbols = list(symbols)
        with self.engine.connect() as conn:
            found = dict(
                conn.execute(
                    select(Price.symbol, func.max(Price.date))
                    .where(Price.symbol.in_(symbols))
                    .group_by(Price.symbol)
                ).all()
            )
        return {s: found.get(s) for s in symbols}

    def load(
        self, symbol: str, start: dt.date | None = None, end: dt.date | None = None
    ) -> pd.DataFrame:
        q = select(Price.date, *[getattr(Price, c) for c in OHLCV_COLUMNS]).where(
            Price.symbol == symbol
        )
        if start:
            q = q.where(Price.date >= start)
        if end:
            q = q.where(Price.date <= end)
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(Price.date)).all()
        if not rows:
            return empty_frame()
        df = pd.DataFrame(rows, columns=["date", *OHLCV_COLUMNS])
        df["date"] = pd.to_datetime(df["date"])
        return df.set_index("date").astype("float64")

    def load_many(
        self, symbols: Iterable[str], start: dt.date | None = None, end: dt.date | None = None
    ) -> dict[str, pd.DataFrame]:
        symbols = list(symbols)
        q = select(Price.symbol, Price.date, *[getattr(Price, c) for c in OHLCV_COLUMNS]).where(
            Price.symbol.in_(symbols)
        )
        if start:
            q = q.where(Price.date >= start)
        if end:
            q = q.where(Price.date <= end)
        with self.engine.connect() as conn:
            df = pd.DataFrame(
                conn.execute(q.order_by(Price.symbol, Price.date)).all(),
                columns=["symbol", "date", *OHLCV_COLUMNS],
            )
        if df.empty:
            return {}
        df["date"] = pd.to_datetime(df["date"])
        return {
            str(sym): g.drop(columns="symbol").set_index("date").astype("float64")
            for sym, g in df.groupby("symbol", sort=False)
        }

    # -------------------------------------------------------------- anomalies
    def record_anomalies(self, symbol: str, rep: CleanReport, replace: bool) -> int:
        """Store auto-adjusted splits and unexplained jumps from a cleaning report.

        replace=True (full history load) drops the symbol's previous anomalies first.
        """
        rows = [
            {"symbol": symbol, "date": d.date(), "kind": "auto_adjusted", "value": r}
            for d, r in rep.auto_adjusted
        ] + [{"symbol": symbol, "date": d.date(), "kind": "jump", "value": m} for d, m in rep.jumps]
        with self.engine.begin() as conn:
            if replace:
                conn.execute(delete(PriceAnomaly).where(PriceAnomaly.symbol == symbol))
            for row in rows:
                stmt = _insert(self.engine, PriceAnomaly.__table__).values(**row)
                conn.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["symbol", "date", "kind"], set_={"value": row["value"]}
                    )
                )
        return len(rows)

    def load_anomalies(self, symbol: str | None = None) -> pd.DataFrame:
        q = select(PriceAnomaly.symbol, PriceAnomaly.date, PriceAnomaly.kind, PriceAnomaly.value)
        if symbol:
            q = q.where(PriceAnomaly.symbol == symbol)
        with self.engine.connect() as conn:
            rows = conn.execute(q.order_by(PriceAnomaly.symbol, PriceAnomaly.date)).all()
        return pd.DataFrame(rows, columns=["symbol", "date", "kind", "value"])
