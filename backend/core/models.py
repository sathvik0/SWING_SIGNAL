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


# ------------------------------------------------------------------ F&O and delivery data
# Raw values exactly as NSE published them that day (not split-adjusted). Adjustment for
# splits and renamed symbols happens when they are loaded (backend/data/fno_store.py).
# WITHOUT ROWID keeps these large tables compact on SQLite; ignored on Postgres.
_COMPACT = {"sqlite_with_rowid": False}


class FnoFuture(Base):
    """One stock-futures contract on one day. oi in shares, value in rupees."""

    __tablename__ = "fno_futures"
    __table_args__ = _COMPACT

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    expiry: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    settle: Mapped[float | None] = mapped_column(Float)
    contracts: Mapped[int | None] = mapped_column(BigInteger)
    value: Mapped[float | None] = mapped_column(Float)
    oi: Mapped[int] = mapped_column(BigInteger)
    lot: Mapped[int | None] = mapped_column(Integer)  # None when it could not be determined


class FnoMember(Base):
    """Which stocks had futures on a given day (the point-in-time F&O universe)."""

    __tablename__ = "fno_members"
    __table_args__ = _COMPACT

    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)


class FnoBan(Base):
    """Stocks in the F&O ban period on trade date `date` (published the evening before)."""

    __tablename__ = "fno_ban"
    __table_args__ = _COMPACT

    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)


class NseCash(Base):
    """Unadjusted cash-market bar. Covers past F&O stocks that Yahoo no longer serves."""

    __tablename__ = "nse_cash"
    __table_args__ = _COMPACT

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    prev_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(BigInteger)
    turnover: Mapped[float | None] = mapped_column(Float)


class NseDelivery(Base):
    __tablename__ = "nse_delivery"
    __table_args__ = _COMPACT

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    traded_qty: Mapped[int] = mapped_column(BigInteger)
    deliv_qty: Mapped[int] = mapped_column(BigInteger)


class NseAction(Base):
    """Corporate action. factor = new shares per old share (1:1 bonus = 2), None if n/a."""

    __tablename__ = "nse_actions"
    __table_args__ = _COMPACT

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ex_date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(200), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    factor: Mapped[float | None] = mapped_column(Float)


class NseMeeting(Base):
    """Board meeting notice. `announced` = first daily file that listed it, so backtests
    can tell what was already known on a given day."""

    __tablename__ = "nse_meetings"
    __table_args__ = _COMPACT

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    meeting_date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    announced: Mapped[dt.date] = mapped_column(Date)
    results: Mapped[bool] = mapped_column(Boolean)  # financial results on the agenda
    purpose: Mapped[str | None] = mapped_column(String(300))


class SymbolChange(Base):
    __tablename__ = "symbol_changes"

    old: Mapped[str] = mapped_column(String(32), primary_key=True)
    new: Mapped[str] = mapped_column(String(32), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)


class NseFile(Base):
    """Download log: what we have for each source and day. The coverage page reads this.

    status  ok       stored
            missing  NSE has no file although the market was open (final)
            pending  not published yet; tried again on the next update
            error    download or parsing failed; tried again on the next update
            holiday  market closed
    """

    __tablename__ = "nse_files"
    __table_args__ = _COMPACT

    source: Mapped[str] = mapped_column(String(12), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    rows: Mapped[int] = mapped_column(Integer, default=0)
    origin: Mapped[str] = mapped_column(String(10), default="download")  # download | manual
    detail: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
