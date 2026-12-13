"""ORM models for the data layer. Later steps add signals/backtests/llm tables."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.db import Base


class Symbol(Base):
    """A tradable stock or an index. `symbol` is the NSE symbol (no .NS suffix)."""

    __tablename__ = "symbols"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200))
    industry: Mapped[str | None] = mapped_column(String(100))  # sector mapping
    isin: Mapped[str | None] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(10), default="equity")  # equity | index
    universes: Mapped[str] = mapped_column(String(200), default="")  # comma-separated
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    first_date: Mapped[dt.date | None] = mapped_column(Date)
    last_date: Mapped[dt.date | None] = mapped_column(Date)
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Price(Base):
    """Daily OHLCV.

    open/high/low/close/volume are split- and bonus-adjusted (as Yahoo serves them),
    which matches what charting platforms show. adj_close additionally folds in
    dividends; strategies use the split-adjusted OHLC so levels match live charts.
    """

    __tablename__ = "prices"

    symbol: Mapped[str] = mapped_column(
        String(32), ForeignKey("symbols.symbol", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    adj_close: Mapped[float] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(BigInteger)


class UpdateRun(Base):
    """One execution of the data updater, for the UI's 'last updated' and error report."""

    __tablename__ = "update_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    universe: Mapped[str] = mapped_column(String(32))
    symbols_total: Mapped[int] = mapped_column(Integer, default=0)
    symbols_updated: Mapped[int] = mapped_column(Integer, default=0)
    symbols_resynced: Mapped[int] = mapped_column(Integer, default=0)
    symbols_failed: Mapped[int] = mapped_column(Integer, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[str | None] = mapped_column(Text)  # JSON {symbol: message}


class PriceAnomaly(Base):
    """Data events strategies/backtests must know about.

    kind = 'auto_adjusted'  split/bonus gap the source had not adjusted; we back-adjusted
                            history by `value` (price ratio)
    kind = 'jump'           close-to-close move > 50% left as-is (demerger, relisting,
                            crash); `value` is the move as a fraction. Signals and trades
                            spanning these dates are excluded from step 3 on.
    """

    __tablename__ = "price_anomalies"

    symbol: Mapped[str] = mapped_column(
        String(32), ForeignKey("symbols.symbol", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    value: Mapped[float] = mapped_column(Float)
    detected_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
