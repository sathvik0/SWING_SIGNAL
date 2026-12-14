"""Incremental OHLCV updater.

- First load: `history_years` of history per symbol.
- Daily: re-fetch the last `incremental_overlap_days` and upsert. If the overlapping
  closes disagree with what is stored, Yahoo reports a split/bonus in the window, or a
  split-like gap appears that the source did not adjust, the symbol's full history is
  re-downloaded and re-cleaned (so any back-adjustment covers all of history).
- Split/bonus gaps the source never adjusted are back-adjusted during cleaning; other
  >50% moves are stored in `price_anomalies` for later steps to exclude.
- Symbols with no fresh bar for `inactive_after_days` are marked inactive (delisted /
  suspended / renamed) and kept for history; they reactivate if data reappears.
- One failing symbol never aborts the run; failures are logged and stored on the run.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy.orm import Session

from backend.core.config import DataConfig
from backend.core.models import UpdateRun
from backend.data.cleaning import clean_ohlcv, detect_unadjusted_actions, find_gaps
from backend.data.providers.base import DataProvider
from backend.data.store import PriceStore

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
SESSION_FINAL = dt.time(16, 0)  # NSE closes 15:30 IST; bars are final a little later


def last_complete_session(now: dt.datetime | None = None) -> dt.date:
    """Latest date whose daily bar is final. Before 16:00 IST today's bar is still
    forming (Yahoo serves it live), so it must not be stored as a completed day."""
    now = (now or dt.datetime.now(dt.UTC)).astimezone(IST)
    return now.date() if now.time() >= SESSION_FINAL else now.date() - dt.timedelta(days=1)


@dataclass
class UpdateReport:
    total: int = 0
    updated: list[str] = field(default_factory=list)
    resynced: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    deactivated: list[str] = field(default_factory=list)
    reactivated: list[str] = field(default_factory=list)
    rows_written: int = 0

    def summary(self) -> str:
        return (
            f"{self.total} symbols: {len(self.updated)} updated, {len(self.resynced)} re-synced, "
            f"{len(self.failed)} failed, {len(self.deactivated)} deactivated, "
            f"{self.rows_written} rows written"
        )


class DataUpdater:
    def __init__(
        self,
        provider: DataProvider,
        store: PriceStore,
        cfg: DataConfig,
        today: dt.date | None = None,
    ) -> None:
        self.provider = provider
        self.store = store
        self.cfg = cfg
        # last date we accept bars for; anything later is an unfinished session
        self.today = today or last_complete_session()

    # ------------------------------------------------------------------ public
    def update(self, symbols: list[str], universe: str = "custom") -> UpdateReport:
        """Update the given symbols plus the benchmark index. Records an UpdateRun row."""
        started = dt.datetime.now(dt.UTC)
        index = self.cfg.index_symbol
        all_symbols = list(dict.fromkeys([index, *symbols]))
        report = UpdateReport(total=len(all_symbols))

        last = self.store.last_dates(all_symbols)
        new = [s for s in all_symbols if last[s] is None]
        existing = [s for s in all_symbols if last[s] is not None]

        if new:
            start = self.today - dt.timedelta(days=int(self.cfg.history_years * 365.25))
            log.info("initial load of %d symbols from %s", len(new), start)
            self._process(new, start, last, report)
        if existing:
            start = min(last[s] for s in existing) - dt.timedelta(
                days=self.cfg.incremental_overlap_days
            )
            log.info("incremental update of %d symbols from %s", len(existing), start)
            self._process(existing, start, last, report)

        self._mark_activity(all_symbols, report)
        self._record_run(started, universe, report)
        log.info("update finished: %s", report.summary())
        return report

    # ---------------------------------------------------------------- internal
    def _process(
        self,
        symbols: list[str],
        start: dt.date,
        last: dict[str, dt.date | None],
        report: UpdateReport,
    ) -> None:
        result = self.provider.fetch_daily(symbols, start, self.today)
        for sym, err in result.errors.items():
            self._fail(sym, err, report)

        for sym, raw in result.data.items():
            raw = raw[raw.index <= pd.Timestamp(self.today)]
            try:
                incremental = last.get(sym) is not None
                # incremental windows are cleaned without split-fixing: a fix must cover
                # all of history, so a split-like gap forces a full re-sync instead
                df, rep = clean_ohlcv(
                    raw, is_index=sym.startswith("^"), fix_unadjusted=not incremental
                )
                if df.empty:
                    self._fail(sym, "no valid bars after cleaning", report)
                    continue
                if incremental and self._needs_resync(
                    sym, df, result.splits.get(sym), last[sym]
                ):
                    self._resync(sym, report)
                    continue
                self._log_cleaning(sym, rep)
                report.rows_written += self.store.upsert_prices(sym, df)
                self.store.record_anomalies(sym, rep, replace=not incremental)
                report.updated.append(sym)
                self.store.set_symbol_fields(sym, last_error=None)
            except Exception as exc:  # never let one symbol abort the run
                log.exception("%s: failed to store data", sym)
                self._fail(sym, f"{type(exc).__name__}: {exc}", report)

    @staticmethod
    def _log_cleaning(sym: str, rep) -> None:
        for d, r in rep.auto_adjusted:
            log.warning("%s: unadjusted split/bonus on %s (ratio %.3g) back-adjusted",
                        sym, d.date(), r)
        if rep.suspicious_jumps:
            log.warning("%s: large moves kept as anomalies: %s", sym, rep.suspicious_jumps[:3])

    def _needs_resync(
        self,
        sym: str,
        fetched: pd.DataFrame,
        splits: pd.Series | None,
        last_date: dt.date,
    ) -> bool:
        if splits is not None and not splits.empty:
            log.info("%s: split/bonus %s in update window -> full re-sync", sym, splits.to_dict())
            return True
        overlap_start = fetched.index.min().date()
        stored_df = self.store.load(
            sym, start=overlap_start - dt.timedelta(days=10), end=last_date
        )
        before = stored_df[stored_df.index < fetched.index.min()].tail(1)
        if detect_unadjusted_actions(pd.concat([before, fetched])):
            log.info("%s: split-like gap not adjusted by source -> full re-sync", sym)
            return True
        stored = stored_df["close"]
        common = stored.index.intersection(fetched.index)
        if common.empty:
            return False
        diff = (fetched.loc[common, "close"] / stored.loc[common] - 1).abs().max() * 100
        if diff > self.cfg.resync_tolerance_pct:
            log.info("%s: history revised by up to %.2f%% -> full re-sync", sym, diff)
            return True
        return False

    def _resync(self, sym: str, report: UpdateReport) -> None:
        start = self.today - dt.timedelta(days=int(self.cfg.history_years * 365.25))
        result = self.provider.fetch_daily([sym], start, self.today)
        if sym not in result.data:
            self._fail(sym, f"re-sync failed: {result.errors.get(sym, 'no data')}", report)
            return
        raw = result.data[sym]
        df, rep = clean_ohlcv(raw[raw.index <= pd.Timestamp(self.today)],
                              is_index=sym.startswith("^"))
        self._log_cleaning(sym, rep)
        gaps = find_gaps(df.index)
        if gaps:
            log.info("%s: %d long gaps in history (suspensions?) e.g. %s", sym, len(gaps), gaps[0])
        report.rows_written += self.store.replace_prices(sym, df)
        self.store.record_anomalies(sym, rep, replace=True)
        report.resynced.append(sym)
        self.store.set_symbol_fields(sym, last_error=None)

    def _fail(self, sym: str, err: str, report: UpdateReport) -> None:
        report.failed[sym] = err
        log.warning("%s: %s", sym, err)
        try:
            self.store.ensure_symbol(sym)
            self.store.set_symbol_fields(sym, last_error=err[:1000])
        except Exception:  # pragma: no cover - DB down; already logged above
            log.exception("could not record error for %s", sym)

    def _mark_activity(self, symbols: list[str], report: UpdateReport) -> None:
        last = self.store.last_dates(symbols)
        reference = last.get(self.cfg.index_symbol) or self.today
        cutoff = reference - dt.timedelta(days=self.cfg.inactive_after_days)
        info = self.store.symbol_info(symbols)
        for sym in symbols:
            was_active = bool(info.loc[sym, "active"]) if sym in info.index else True
            is_active = last[sym] is not None and last[sym] >= cutoff
            if was_active and not is_active and last[sym] is not None:
                report.deactivated.append(sym)
                self.store.set_symbol_fields(sym, active=False)
            elif not was_active and is_active:
                report.reactivated.append(sym)
                self.store.set_symbol_fields(sym, active=True)

    def _record_run(self, started: dt.datetime, universe: str, report: UpdateReport) -> None:
        with Session(self.store.engine) as s:
            s.add(
                UpdateRun(
                    started_at=started,
                    finished_at=dt.datetime.now(dt.UTC),
                    universe=universe,
                    symbols_total=report.total,
                    symbols_updated=len(report.updated),
                    symbols_resynced=len(report.resynced),
                    symbols_failed=len(report.failed),
                    rows_written=report.rows_written,
                    errors=json.dumps(report.failed) if report.failed else None,
                )
            )
            s.commit()
