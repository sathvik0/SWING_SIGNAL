"""Fills the F&O tables from NSE's daily files, newest day first.

A day/file pair is fetched once. `missing` is final only when the file is well overdue;
until then it stays `pending` and is retried, and so are errors. With a time budget the
10-year history builds up over several runs, and an interrupted run loses nothing.
"""

from __future__ import annotations

import csv
import datetime as dt
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from backend.core.config import AppConfig
from backend.data.fno_store import FnoStore
from backend.data.providers.nse_archive import (
    SOURCES,
    NSEArchive,
    ParseError,
    RawFile,
    WrongDay,
    identify,
    parse_ban,
    parse_bundle,
    parse_delivery,
    parse_delivery_prices,
    parse_fo,
    parse_symbol_changes,
)
from backend.data.store import PriceStore
from backend.data.updater import IST

log = logging.getLogger(__name__)

PAST_MEMBERS = "fno_past.txt"  # every stock ever seen in F&O, beside the universe files
FINAL_AFTER_DAYS = 5  # a file still absent this long after its day is never coming
PUBLISHED_FROM = dt.time(18, 0)  # nothing useful exists for today before this
FINAL = ("ok", "missing", "holiday")
FNO_UNIVERSE = "fno"


@dataclass
class FnoReport:
    counts: Counter = field(default_factory=Counter)
    problems: list[str] = field(default_factory=list)
    left: int = 0  # day/file pairs still to fetch
    seconds: float = 0.0

    def summary(self) -> str:
        c = self.counts
        return (f"NSE files: {c['ok']} stored, {c['pending']} not published yet, "
                f"{c['missing']} missing, {c['error']} failed, {c['holiday']} on holidays; "
                f"{self.left} still to fetch ({self.seconds:.0f}s)")


class FnoUpdater:
    def __init__(self, store: PriceStore, cfg: AppConfig, archive: NSEArchive | None = None,
                 now: dt.datetime | None = None) -> None:
        self.prices = store
        self.fno = FnoStore(store.engine)
        self.cfg = cfg
        self.archive = archive or NSEArchive(cfg.fno.requests_per_second)
        now = (now or dt.datetime.now(dt.UTC)).astimezone(IST)
        self.today = now.date()
        self.last_day = self.today if now.time() >= PUBLISHED_FROM else (
            self.today - dt.timedelta(days=1))

    # ------------------------------------------------------------------ which days
    def _calendar(self) -> set[dt.date]:
        return {d.date() for d in self.prices.load(self.cfg.data.index_symbol).index}

    def days(self, start: dt.date | None = None, end: dt.date | None = None) -> list[dt.date]:
        """Days NSE should have files for, newest first: every weekday, plus weekend sessions
        the index series knows about. Others are found by `_weekend_probes`."""
        end = min(end or self.last_day, self.last_day)
        start = start or self.last_day - dt.timedelta(
            days=round(self.cfg.fno.history_years * 365.25))
        cal = self._calendar()
        n = (end - start).days
        every = (end - dt.timedelta(days=i) for i in range(n + 1))
        return [d for d in every if d.weekday() < 5 or d in cal]

    def _weekend_probes(self, start: dt.date | None, end: dt.date | None) -> set[dt.date]:
        """NSE sometimes trades on a weekend (Diwali, Budget day, drills), and Yahoo's index
        series often lacks those days. Skipping one would make the next day's OI change and
        returns cover two sessions, so each weekend day gets one request to find out."""
        end = min(end or self.last_day, self.last_day)
        start = start or self.last_day - dt.timedelta(
            days=round(self.cfg.fno.history_years * 365.25))
        cal = self._calendar()
        every = (end - dt.timedelta(days=i) for i in range((end - start).days + 1))
        return {d for d in every if d.weekday() >= 5 and d not in cal}

    # ------------------------------------------------------------------ download
    def update(self, start: dt.date | None = None, end: dt.date | None = None,
               budget_min: float | None = None, refetch: bool = False) -> FnoReport:
        t0 = time.monotonic()
        rep = FnoReport()
        self._refresh_symbol_changes(rep)
        done = set() if refetch else {
            (f.source, f.date) for f in self.fno.files().itertuples() if f.status in FINAL}
        probes = self._weekend_probes(start, end)
        days = sorted({*self.days(start, end), *probes}, reverse=True)
        todo = [(d, [s for s in SOURCES if (s, d) not in done]) for d in days]
        todo = [(d, srcs) for d, srcs in todo if srcs]
        keep = self._keep()
        cal = self._calendar()
        step = 10  # days downloaded together, then stored in order
        with ThreadPoolExecutor(self.cfg.fno.workers) as pool:
            for i in range(0, len(todo), step):
                if budget_min is not None and time.monotonic() - t0 > budget_min * 60:
                    rep.left = sum(len(s) for _, s in todo[i:])
                    break
                part = todo[i:i + step]
                got = {(d, s): pool.submit(self.archive.fetch, s, d) for d, ss in part
                       for s in ss if d not in probes or s == "fo" or "fo" not in ss}
                for d, ss in part:
                    if d in probes and "fo" in ss and got[d, "fo"].result().status != "ok":
                        if got[d, "fo"].result().status == "missing" and (
                                self.today - d).days >= 2:
                            for s in ss:
                                self.fno.log_file(s, d, "holiday", 0, "")
                        continue  # closed, or too early to tell: asked again next time
                    files = {s: got[d, s].result() if (d, s) in got else self.archive.fetch(s, d)
                             for s in ss}
                    self._store_day(d, files, keep, cal, rep)
                if i and i % 200 == 0:
                    log.info("F&O data: back to %s (%d of %d days)", part[-1][0], i, len(todo))
        self.fno.clear_cache()
        self.write_universe()
        rep.seconds = time.monotonic() - t0
        log.info(rep.summary())
        return rep

    def _refresh_symbol_changes(self, rep: FnoReport) -> None:
        f = self.archive.fetch_symbol_changes()
        try:
            if f.status != "ok":
                raise ParseError(f.detail)
            self.fno.save_symbol_changes(parse_symbol_changes(f.content))
        except ParseError as e:
            rep.problems.append(f"symbol changes: {e}")
            log.warning("symbol changes not refreshed: %s", e)

    def _keep(self) -> set[str]:
        """Stocks whose cash and delivery rows are stored: anything ever in F&O and today's
        Nifty 500, under all their past names.

        Files load newest first, so on a first load a stock that left F&O for good would only
        become known once its later prices had been passed over. PAST_MEMBERS lists those
        stocks up front."""
        seed = self.cfg.path(self.cfg.data.universes_dir) / PAST_MEMBERS
        past = set(seed.read_text(encoding="utf-8").split()) if seed.exists() else set()
        return self.fno.alias_names(
            past | self.fno.ever_members() | set(self.prices.get_symbols("nifty500")))

    def _store_day(self, day: dt.date, files: dict[str, RawFile], keep: set[str],
                   cal: set[dt.date], rep: FnoReport) -> None:
        # NSE closed: no market file at all on a weekday the index did not trade either
        market = [files[s].status for s in ("fo", "bundle") if s in files]
        closed = len(market) == 2 and set(market) == {"missing"} and day not in cal
        overdue = (self.today - day).days > FINAL_AFTER_DAYS
        for source in SOURCES:  # futures first: they decide which stocks to keep
            if source not in files:
                continue
            f = files[source]
            if f.status == "ok" and not closed:
                self.store_file(source, day, f, keep, rep)
                continue
            status, detail = f.status, f.detail
            if closed and (self.today - day).days >= 2:
                status, detail = "holiday", ""
            elif status == "missing" and not overdue:
                status, detail = "pending", "not published yet"
            elif status == "error":
                rep.problems.append(f"{day} {source}: {detail}")
                log.warning("%s %s failed: %s", day, source, detail)
            elif status == "missing":
                log.info("%s %s: NSE has no file", day, source)
            self.fno.log_file(source, day, status, 0, detail)
            rep.counts[status] += 1

    def store_file(self, source: str, day: dt.date, f: RawFile, keep: set[str] | None,
                   rep: FnoReport, origin: str = "download") -> bool:
        try:
            if source == "fo":
                df = parse_fo(f.content, day, f.name)
                n = self.fno.save_futures(day, df)
                if keep is not None:
                    new = set(df["symbol"]) - keep
                    keep |= self.fno.alias_names(new) if new else set()
            elif source == "delivery":
                n = self.fno.save_delivery(day, parse_delivery(f.content, day, f.name), keep)
                if (px := parse_delivery_prices(f.content, f.name)) is not None:
                    self.fno.save_cash(day, px, keep, only_new=True)
            elif source == "ban":
                n = self.fno.save_ban(day, parse_ban(f.content, day, f.name))
            else:
                b = parse_bundle(f.content, day, f.name)
                if not self.fno.prices_fit_futures(day, b.prices):
                    # 2 Jan 2018 holds the prices of 2 Jan 2019
                    log.warning("%s: %s holds another day's prices", day, f.name)
                    f = self.archive.fetch_plain_prices(day)
                    if f.status != "ok":
                        raise ParseError("prices do not match that day's futures")
                    b = parse_bundle(f.content, day, f.name)
                n = self.fno.save_cash(day, b.prices, keep)
                self.fno.save_actions(b.actions, keep)
                self.fno.save_meetings(day, b.meetings, keep)
        except WrongDay as e:
            old = (self.today - day).days > FINAL_AFTER_DAYS
            if origin == "download" and old:  # NSE will not replace it now
                self.fno.log_file(source, day, "missing", 0, str(e), origin)
                rep.counts["missing"] += 1
                return False
            if origin == "manual":  # nothing to log: it says nothing about `day`
                rep.problems.append(f"skipped {e}")
                return False
            return self._unreadable(source, day, f, e, origin, rep)
        except (ParseError, KeyError, UnicodeDecodeError) as e:
            return self._unreadable(source, day, f, e, origin, rep)
        self.fno.log_file(source, day, "ok", n, None, origin)
        rep.counts["ok"] += 1
        return True

    def _unreadable(self, source: str, day: dt.date, f: RawFile, e: Exception, origin: str,
                    rep: FnoReport) -> bool:
        detail = f"could not read {f.name}: {e}"
        self.fno.log_file(source, day, "error", 0, detail, origin)
        rep.counts["error"] += 1
        rep.problems.append(f"{day} {source}: {detail}")
        log.warning("%s %s: %s", day, source, detail)
        return False

    # ------------------------------------------------------------------ manual import
    def import_path(self, path: Path) -> FnoReport:
        """Load files someone downloaded from NSE by hand (a file or a folder). They keep
        their original NSE names, which say what they are and for which day."""
        rep = FnoReport()
        if not self.fno.has_symbol_changes():  # needed to recognise stocks under old names
            self._refresh_symbol_changes(rep)
        files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        found = []
        for p in files:
            if hit := identify(p.name):
                found.append((hit[1], SOURCES.index(hit[0]), hit[0], p))
            elif p.name.lower() == "symbolchange.csv":
                self.fno.save_symbol_changes(parse_symbol_changes(p.read_bytes()))
            else:
                rep.problems.append(f"{p.name}: not a file name NSE uses, skipped")
        keep = self._keep()
        # all futures files first: they decide which stocks' prices to keep
        for day, _, source, p in sorted(found, key=lambda x: (x[2] != "fo", -x[0].toordinal(),
                                                              x[1])):
            self.store_file(source, day, RawFile("ok", p.name, p.read_bytes()), keep, rep,
                            origin="manual")
        self.fno.clear_cache()
        self.write_universe()
        return rep

    # ------------------------------------------------------------------ universe file
    def write_universe(self) -> int:
        """data/universes/fno.csv = stocks in F&O on the latest loaded day, so "F&O stocks"
        works like any other universe. Backtests must use FnoStore.membership() instead."""
        syms = self.fno.current_members()
        if len(syms) < self.cfg.fno.min_members:
            return 0
        info = self.prices.symbol_info()
        folder = self.cfg.path(self.cfg.data.universes_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path, seed = folder / f"{FNO_UNIVERSE}.csv", folder / PAST_MEMBERS
        past = set(seed.read_text(encoding="utf-8").split()) if seed.exists() else set()
        seed.write_text("\n".join(sorted(past | self.fno.ever_members())) + "\n",
                        encoding="utf-8")
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["Company Name", "Industry", "Symbol", "Series", "ISIN Code"])
            for s in syms:
                row = info.loc[s] if s in info.index else {}
                w.writerow([row.get("name") or "", row.get("industry") or "", s, "EQ",
                            row.get("isin") or ""])
        return len(syms)


def refresh_quietly(cfg: AppConfig, store: PriceStore, budget_min: float) -> FnoReport | None:
    """For the daily run: an NSE problem must never stop the rest of the scan. Whatever did
    not arrive is in the file log and shows on the Data coverage page."""
    from backend.core.db import upgrade_db
    from backend.data.universe import sync_universes_to_db

    try:
        upgrade_db(store.engine)
        # the index lists decide which stocks' delivery data is kept
        sync_universes_to_db(store, cfg.path(cfg.data.universes_dir))
        return FnoUpdater(store, cfg).update(budget_min=budget_min)
    except Exception:
        log.exception("F&O data update failed")
        return None
