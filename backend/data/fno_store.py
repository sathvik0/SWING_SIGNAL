"""Storage and point-in-time reads for F&O, delivery and corporate-action data.

Tables hold what NSE published on the day. Everything that needs hindsight-free care is
done on the way out:

- renamed stocks: a symbol's history includes its older names, each only up to the day it
  was renamed (symbols get reused, so dates matter)
- splits and bonuses: prices, volumes and open interest before the ex-date are put on
  today's share basis, but only when the price move on the ex-date confirms the action
- open-interest change is like for like: a contract that expired yesterday is left out of
  yesterday's total too, so expiry and rollover do not look like falling OI
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from collections.abc import Iterable
from functools import cached_property

import numpy as np
import pandas as pd
from sqlalchemy import Engine, func, select

from backend.core.models import (
    FnoBan,
    FnoFuture,
    FnoMember,
    NseAction,
    NseCash,
    NseDelivery,
    NseFile,
    NseMeeting,
    Price,
    SymbolChange,
)
from backend.data.cleaning import COMMON_RATIOS, detect_unadjusted_actions
from backend.data.store import _insert

CASH_COLUMNS = ["open", "high", "low", "close", "prev_close", "volume", "turnover"]


def _clean(v):
    if v is None or v is pd.NaT or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, pd.Timestamp):
        return v.date()
    return v.item() if isinstance(v, np.generic) else v


class FnoStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ------------------------------------------------------------------ writing
    def _upsert(self, conn, model, df: pd.DataFrame, ints: tuple[str, ...] = (),
                only_new: bool = False) -> int:
        if df.empty:
            return 0
        cols = {}
        for c in df.columns:
            vals = [_clean(v) for v in df[c].tolist()]
            cols[c] = [None if v is None else int(v) for v in vals] if c in ints else vals
        rows = [dict(zip(cols, r, strict=True)) for r in zip(*cols.values(), strict=True)]
        table = model.__table__
        keys = [c.name for c in table.primary_key]
        stmt = _insert(self.engine, table)
        rest = {c: stmt.excluded[c] for c in rows[0] if c not in keys}
        stmt = (stmt.on_conflict_do_nothing(index_elements=keys) if only_new or not rest
                else stmt.on_conflict_do_update(index_elements=keys, set_=rest))
        conn.execute(stmt, rows)
        return len(rows)

    def save_futures(self, day: dt.date, df: pd.DataFrame) -> int:
        live = df[df["expiry"] >= pd.Timestamp(day)]
        members = pd.DataFrame({"date": day, "symbol": sorted(live["symbol"].unique())})
        with self.engine.begin() as conn:
            conn.execute(FnoMember.__table__.delete().where(FnoMember.date == day))
            self._upsert(conn, FnoMember, members)
            return self._upsert(conn, FnoFuture, live.assign(date=day),
                                ints=("contracts", "oi", "lot"))

    def save_cash(self, day: dt.date, df: pd.DataFrame, keep: set[str] | None = None,
                  only_new: bool = False) -> int:
        """only_new: fill in stocks that have no bar for the day, leave the others alone."""
        d = df if keep is None else df[df["symbol"].isin(keep)]
        with self.engine.begin() as conn:
            return self._upsert(conn, NseCash, d.assign(date=day), ints=("volume",),
                                only_new=only_new)

    def save_delivery(self, day: dt.date, df: pd.DataFrame, keep: set[str] | None = None) -> int:
        d = df if keep is None else df[df["symbol"].isin(keep)]
        with self.engine.begin() as conn:
            return self._upsert(conn, NseDelivery, d.assign(date=day),
                                ints=("traded_qty", "deliv_qty"))

    def save_ban(self, day: dt.date, symbols: list[str]) -> int:
        with self.engine.begin() as conn:
            conn.execute(FnoBan.__table__.delete().where(FnoBan.date == day))
            return self._upsert(conn, FnoBan, pd.DataFrame(
                {"date": [day] * len(symbols), "symbol": symbols}))

    def save_actions(self, df: pd.DataFrame, keep: set[str] | None = None) -> int:
        d = df if keep is None else df[df["symbol"].isin(keep)]
        d = d.assign(purpose=d["purpose"].astype(str).str[:200])
        with self.engine.begin() as conn:
            return self._upsert(conn, NseAction, d)

    def save_meetings(self, day: dt.date, df: pd.DataFrame, keep: set[str] | None = None) -> int:
        """Keeps the earliest `announced` day, and "results" once any notice says so."""
        d = df if keep is None else df[df["symbol"].isin(keep)]
        if d.empty:
            return 0
        d = d.sort_values("results").drop_duplicates(["symbol", "meeting_date"], keep="last")
        t = NseMeeting.__table__
        with self.engine.begin() as conn:
            for rec in d.to_dict("records"):
                key = (t.c.symbol == rec["symbol"]) & (
                    t.c.meeting_date == _clean(rec["meeting_date"]))
                old = conn.execute(select(t.c.announced, t.c.results, t.c.purpose)
                                   .where(key)).first()
                new = {"announced": day, "results": bool(rec["results"]),
                       "purpose": rec["purpose"]}
                if old is None:
                    conn.execute(t.insert().values(
                        symbol=rec["symbol"], meeting_date=_clean(rec["meeting_date"]), **new))
                    continue
                new["announced"] = min(day, old.announced)
                if old.results and not new["results"]:
                    new["results"], new["purpose"] = True, old.purpose
                conn.execute(t.update().where(key).values(**new))
        return len(d)

    def save_symbol_changes(self, df: pd.DataFrame) -> int:
        with self.engine.begin() as conn:
            n = self._upsert(conn, SymbolChange, df)
        self.__dict__.pop("_changes", None)
        return n

    def log_file(self, source: str, day: dt.date, status: str, rows: int = 0,
                 detail: str | None = None, origin: str = "download") -> None:
        row = {"source": source, "date": day, "status": status, "rows": rows, "origin": origin,
               "detail": detail or None, "fetched_at": dt.datetime.now(dt.UTC)}
        with self.engine.begin() as conn:
            stmt = _insert(self.engine, NseFile.__table__).values(**row)
            conn.execute(stmt.on_conflict_do_update(
                index_elements=["source", "date"],
                set_={k: stmt.excluded[k] for k in row if k not in ("source", "date")}))

    # ------------------------------------------------------------------ simple reads
    def files(self) -> pd.DataFrame:
        with self.engine.connect() as conn:
            rows = conn.execute(select(NseFile.source, NseFile.date, NseFile.status,
                                       NseFile.rows, NseFile.origin, NseFile.detail)).all()
        return pd.DataFrame(rows, columns=["source", "date", "status", "rows", "origin",
                                           "detail"])

    def latest(self, source: str) -> dt.date | None:
        with self.engine.connect() as conn:
            return conn.execute(select(func.max(NseFile.date)).where(
                NseFile.source == source, NseFile.status == "ok")).scalar()

    def members(self, day: dt.date) -> list[str]:
        """Stocks that had futures on `day`, under the names used that day. Empty when that
        day's file is not loaded: another day's list is never substituted."""
        with self.engine.connect() as conn:
            return list(conn.execute(select(FnoMember.symbol).where(FnoMember.date == day)
                                     .order_by(FnoMember.symbol)).scalars())

    def current_members(self) -> list[str]:
        with self.engine.connect() as conn:
            day = conn.execute(select(func.max(FnoMember.date))).scalar()
        return self.members(day) if day else []

    def ever_members(self) -> set[str]:
        with self.engine.connect() as conn:
            return set(conn.execute(select(FnoMember.symbol).distinct()).scalars())

    def membership(self) -> pd.DataFrame:
        """Day x stock table of True/False, using today's names."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(FnoMember.date, FnoMember.symbol)).all()
        d = pd.DataFrame(rows, columns=["date", "symbol"])
        if d.empty:
            return pd.DataFrame()
        pairs = d.groupby("symbol")["date"].max()
        moved = {s for s in pairs.index if s in set(self._changes["old"])}
        d["symbol"] = [self.canonical(s, x) if s in moved else s
                       for s, x in zip(d["symbol"], d["date"], strict=True)]
        d["date"] = pd.to_datetime(d["date"])
        return pd.crosstab(d["date"], d["symbol"]).astype(bool)

    def banned(self, day: dt.date) -> list[str]:
        with self.engine.connect() as conn:
            return list(conn.execute(select(FnoBan.symbol).where(FnoBan.date == day)).scalars())

    def ban_for_entry_after(self, day: dt.date) -> tuple[dt.date | None, list[str]]:
        """The ban list that applies to a trade opened on the session after `day`, which NSE
        publishes the evening before. Falls back to the list of `day` itself while the next
        one is not loaded. An "ok" file with no rows is a real, empty list."""
        t = NseFile
        with self.engine.connect() as conn:
            days = conn.execute(select(t.date).where(
                t.source == "ban", t.status == "ok", t.date >= day,
                t.date <= day + dt.timedelta(days=10)).order_by(t.date)).scalars().all()
        later = [d for d in days if d > day]
        use = later[0] if later else (days[0] if days else None)
        return use, self.banned(use) if use else []

    # ------------------------------------------------------------------ renames
    @cached_property
    def _changes(self) -> pd.DataFrame:
        with self.engine.connect() as conn:
            rows = conn.execute(select(SymbolChange.old, SymbolChange.new, SymbolChange.date)
                                .order_by(SymbolChange.date)).all()
        return pd.DataFrame(rows, columns=["old", "new", "date"])

    def canonical(self, symbol: str, on: dt.date) -> str:
        """Today's name of the stock that traded as `symbol` on day `on`."""
        for _ in range(10):
            c = self._changes
            hit = c[(c["old"] == symbol) & (c["date"] > on)]
            if hit.empty:
                return symbol
            symbol, on = hit.iloc[0]["new"], hit.iloc[0]["date"]
        return symbol

    def aliases(self, symbol: str) -> list[tuple[str, dt.date | None, dt.date | None]]:
        """[(name, from, before)]: every name this stock has traded under. `before` is the
        first day it no longer used that name."""
        out: list[tuple[str, dt.date | None, dt.date | None]] = []
        before: dt.date | None = None
        seen = {symbol}
        while True:
            c = self._changes
            hit = c[c["new"] == symbol]
            if before is not None:
                hit = hit[hit["date"] <= before]
            if hit.empty or hit.iloc[-1]["old"] in seen:
                return [*out, (symbol, None, before)]
            start = hit.iloc[-1]["date"]
            out.append((symbol, start, before))
            symbol, before = hit.iloc[-1]["old"], start
            seen.add(symbol)

    def has_symbol_changes(self) -> bool:
        with self.engine.connect() as conn:
            return conn.execute(select(SymbolChange.old).limit(1)).first() is not None

    def alias_names(self, symbols: Iterable[str]) -> set[str]:
        return {a for s in symbols for a, _, _ in self.aliases(s)}

    def _load(self, model, cols: list[str], symbol: str) -> pd.DataFrame:
        frames = []
        with self.engine.connect() as conn:
            for name, start, before in self.aliases(symbol):
                q = select(*[getattr(model, c) for c in cols]).where(model.symbol == name)
                # files can switch to the new name a few days either side of the official
                # date, so allow slack and let the newer name win on overlapping days
                if start:
                    q = q.where(model.date >= start - dt.timedelta(days=7))
                if before:
                    q = q.where(model.date < before + dt.timedelta(days=7))
                frames.append(pd.DataFrame(conn.execute(q).all(), columns=cols))
        frames = [f for f in frames if len(f)]
        if not frames:
            return pd.DataFrame(columns=cols)
        d = pd.concat(frames, ignore_index=True)
        d["date"] = pd.to_datetime(d["date"])
        return d

    # ------------------------------------------------------------------ corporate actions
    def prices_fit_futures(self, day: dt.date, prices: pd.DataFrame) -> bool:
        """Are these cash prices from `day`? Near-month futures close within a percent or so
        of the share, so a file holding another day's prices stands out."""
        q = select(FnoFuture.symbol, FnoFuture.expiry, FnoFuture.close).where(
            FnoFuture.date == day, FnoFuture.contracts > 0)
        with self.engine.connect() as conn:
            f = pd.DataFrame(conn.execute(q).all(), columns=["symbol", "expiry", "fut"])
        f = f.sort_values("expiry").drop_duplicates("symbol")
        both = f.merge(prices[["symbol", "close"]], on="symbol")
        if len(both) < 20:
            return True  # nothing to compare with
        off = (both["fut"].astype(float) / both["close"].astype(float) - 1).abs()
        return bool(off.median() < 0.03)

    def split_factors(self, symbol: str) -> pd.Series:
        """Split/bonus multipliers by ex-date (2.0 for a 1:1 bonus); see split_table."""
        return self.split_table(symbol)["factor"]

    def split_table(self, symbol: str) -> pd.DataFrame:
        """factor and source by ex-date.

        announced  NSE listed it and the stock really opened at the new price level that day
                   (notices get postponed or worded badly, so a notice alone is not enough)
        detected   NSE's files never listed it, but price opened and closed at a standard
                   split ratio and, for F&O stocks, open interest grew by the same ratio
        """
        a = self._load_actions(symbol)
        demergers = list(a.loc[a["kind"] == "demerger", "ex_date"])
        a = a[a["factor"].notna()]
        px = self._load(NseCash, ["date", "open", "high", "low", "close", "volume"], symbol)
        px = px.drop_duplicates("date").set_index("date").sort_index().astype(float)
        out: dict[pd.Timestamp, float] = {}
        for ex, g in a.groupby("ex_date"):
            # A split and a bonus on one day multiply. The same action can be listed twice,
            # sometimes with a wrong ratio first, so try each and see which the price fits.
            g = g[~((g["kind"] != "split+bonus") & (g["kind"] == "split+bonus").any())]
            options = {math.prod(c) for c in itertools.product(
                *(set(k["factor"].astype(float)) for _, k in g.groupby("kind")))}
            before, after = px[px.index < ex], px[px.index >= ex]
            if before.empty or after.empty or (after.index[0] - ex).days > 10:
                continue
            seen = before["close"].iloc[-1] / after["open"].iloc[0]
            f = min(options, key=lambda x: abs(math.log(seen / x)))
            size = abs(math.log(f))
            # a 1:10 bonus moves the price 9%, not much more than an ordinary day can hide
            if abs(math.log(seen / f)) < max(size / 2, min(0.08, 0.85 * size)):
                out[after.index[0]] = f
        table = {ex: (f, "announced") for ex, f in out.items()}
        found = dict(detect_unadjusted_actions(px))
        for ex, f in {**self._splits_yahoo_knows(symbol, px), **found}.items():
            if any(abs((ex - d).days) <= 10 for d in demergers):
                continue  # value left the company; the shares were not divided
            if (ex - px.index[px.index < ex][-1]).days > 10:
                continue  # trading was suspended or data is missing: not an overnight move
            if all(abs((ex - x).days) > 10 for x in out) and self._oi_scaled(symbol, ex, f):
                table[ex] = (f, "detected")
        t = pd.DataFrame.from_dict(table, orient="index", columns=["factor", "source"])
        t.index = pd.DatetimeIndex(t.index)
        return t.astype({"factor": float}).sort_index()

    def _splits_yahoo_knows(self, symbol: str, px: pd.DataFrame) -> dict[pd.Timestamp, float]:
        """Overnight drops of 30%+ that Yahoo's split-adjusted series does not show, by a
        standard ratio. Catches splits whose opening price was too far off to recognise
        (360 ONE, Mar 2023: 4 for 1, opened 11% above the new level)."""
        drop = px["close"].shift() / px["close"]
        days = drop.index[(drop > 1.4) | (drop < 1 / 1.4)]
        if days.empty:
            return {}
        q = select(Price.date, Price.close).where(Price.symbol == symbol)
        with self.engine.connect() as conn:
            y = pd.DataFrame(conn.execute(q).all(), columns=["date", "close"])
        if y.empty:
            return {}
        y = pd.Series(y["close"].astype(float).to_numpy(), pd.to_datetime(y["date"])).sort_index()
        out = {}
        for d in days:
            before = px.index[px.index < d][-1]
            if d in y.index and before in y.index:
                step = float(drop[d] / (y[before] / y[d]))
                nice = min((r for c in COMMON_RATIOS for r in (c, 1 / c)),
                           key=lambda r: abs(step / r - 1))
                if abs(step / nice - 1) < 0.02:
                    out[d] = nice
        return out

    def _oi_scaled(self, symbol: str, ex: pd.Timestamp, factor: float) -> bool:
        """Did shares in open interest grow by about `factor` overnight? True when the stock
        had no futures either side, because then there is nothing to contradict it."""
        f = self._load(FnoFuture, ["date", "expiry", "oi"], symbol)
        f = f[pd.to_datetime(f["expiry"]) >= ex] if len(f) else f
        if f.empty:
            return True
        tot = f.groupby("date")["oi"].sum()
        before, after = tot[tot.index < ex].tail(1), tot[tot.index >= ex].head(1)
        near = [abs((d - ex).days) <= 10 for d in (*before.index, *after.index)]
        if len(near) < 2 or not all(near) or before.iloc[0] <= 0 or after.iloc[0] <= 0:
            return True
        return abs(math.log(after.iloc[0] / before.iloc[0] / factor)) < abs(math.log(factor)) / 2

    def _load_actions(self, symbol: str) -> pd.DataFrame:
        cols = ["ex_date", "purpose", "kind", "factor"]
        names = [n for n, _, _ in self.aliases(symbol)]
        with self.engine.connect() as conn:
            rows = conn.execute(select(*[getattr(NseAction, c) for c in cols])
                                .where(NseAction.symbol.in_(names))).all()
        d = pd.DataFrame(rows, columns=cols)
        d["ex_date"] = pd.to_datetime(d["ex_date"])
        return d

    @staticmethod
    def _scale(index: pd.DatetimeIndex, factors: pd.Series) -> np.ndarray:
        """Shares today per share held on each date."""
        m = np.ones(len(index))
        for ex, f in factors.items():
            m[index < ex] *= f
        return m

    # ------------------------------------------------------------------ adjusted series
    def cash(self, symbol: str, adjusted: bool = True,
             splits: pd.Series | None = None) -> pd.DataFrame:
        """Daily cash bars, by default on today's share basis. Pass `splits` (from
        split_factors) when it is already known, to save looking it up again."""
        d = self._load(NseCash, ["date", *CASH_COLUMNS], symbol)
        d = d.drop_duplicates("date").set_index("date").sort_index().astype(float)
        if adjusted and len(d):
            m = self._scale(d.index, self.split_factors(symbol) if splits is None else splits)
            for c in ("open", "high", "low", "close", "prev_close"):
                d[c] = d[c] / m
            d["volume"] = d["volume"] * m
        return d

    def delivery(self, symbol: str) -> pd.Series:
        """Delivered shares as % of shares traded."""
        d = self._load(NseDelivery, ["date", "traded_qty", "deliv_qty"], symbol)
        d = d.drop_duplicates("date").set_index("date").sort_index()
        return (d["deliv_qty"].astype(float) / d["traded_qty"].astype(float) * 100).rename(
            "deliv_pct")

    def futures(self, symbol: str) -> pd.DataFrame:
        """Contract rows as published, sorted by date and expiry."""
        cols = ["date", "expiry", "open", "high", "low", "close", "settle", "contracts",
                "value", "oi", "lot"]
        d = self._load(FnoFuture, cols, symbol).drop_duplicates(["date", "expiry"])
        d["expiry"] = pd.to_datetime(d["expiry"])
        return d.sort_values(["date", "expiry"]).reset_index(drop=True)

    def open_interest(self, symbol: str, futures: pd.DataFrame | None = None,
                      splits: pd.Series | None = None) -> pd.DataFrame:
        """Per day: `oi` = shares over all live expiries on today's share basis, and
        `oi_chg_pct` = like-for-like change on the previous session.

        The change is NaN, never a guess, when the previous session's file is missing and on
        the day a demerger takes effect.
        """
        f = self.futures(symbol) if futures is None else futures
        cols = ["oi", "oi_chg_pct", "expiries"]
        if f.empty:
            return pd.DataFrame(columns=cols)
        # one contract per month. Not keyed on the expiry date: NSE sometimes moves it while
        # the contract is trading (29 to 28 June 2023), which would look like new positions
        month = f["expiry"].dt.to_period("M")
        w = f.assign(month=month).pivot(index="date", columns="month", values="oi").astype(float)
        last = f.groupby(month)["expiry"].last()  # rows are in date order: the final date
        m = self._scale(w.index, self.split_factors(symbol) if splits is None else splits)
        w = w.mul(m, axis=0)
        total = w.sum(axis=1)
        prev = w.shift(1)
        # contracts still alive today, valued yesterday (a contract first listed today was 0)
        alive = last.reindex(w.columns).to_numpy()[None, :] >= w.index.to_numpy()[:, None]
        base = prev.where(alive).sum(axis=1)
        chg = (total / base.where(base > 0) - 1) * 100
        sess = self._fo_sessions
        pos = pd.Series(np.arange(len(sess)), index=sess.index).reindex(w.index)
        broken = (pos.diff() != 1) | sess.reindex(w.index).fillna(True).astype(bool)
        chg[broken.to_numpy()] = np.nan
        # a demerger replaces the contracts, so the two days are not comparable
        a = self._load_actions(symbol)
        for ex in a.loc[a["kind"] == "demerger", "ex_date"].unique():
            chg[chg.index[chg.index >= ex][:1]] = np.nan
        return pd.DataFrame({"oi": total, "oi_chg_pct": chg, "expiries": w.notna().sum(axis=1)})

    @cached_property
    def _fo_sessions(self) -> pd.Series:
        """Days with a futures file -> True if a trading day's file is missing just before."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(NseFile.date, NseFile.status).where(
                NseFile.source == "fo", NseFile.status != "holiday").order_by(NseFile.date)).all()
        d = pd.DataFrame(rows, columns=["date", "status"])
        ok = d["status"] == "ok"
        out = pd.Series(~ok.shift(1, fill_value=True).to_numpy(), index=pd.to_datetime(d["date"]))
        return out[ok.to_numpy()]

    def sessions(self) -> pd.DatetimeIndex:
        """Every day with a futures file."""
        return pd.DatetimeIndex(self._fo_sessions.index)

    def value_events(self, symbol: str) -> list[pd.Timestamp]:
        """Demergers and rights issues: the price drops because value left the share, and it
        is not adjusted for. Signals and trades that touch these days are not reliable."""
        a = self._load_actions(symbol)
        return sorted(a.loc[a["kind"].isin(["demerger", "rights"]), "ex_date"].unique())

    def all_symbols(self) -> list[str]:
        """Every stock that was ever in F&O, under today's name."""
        q = select(FnoMember.symbol, func.max(FnoMember.date)).group_by(FnoMember.symbol)
        with self.engine.connect() as conn:
            return sorted({self.canonical(s, d) for s, d in conn.execute(q).all()})

    def ban_days(self, symbol: str) -> pd.DatetimeIndex:
        """Trade dates on which new positions were not allowed (published the evening before)."""
        d = self._load(FnoBan, ["date"], symbol)
        return pd.DatetimeIndex(sorted(pd.to_datetime(d["date"]).unique()))

    def results_dates(self, symbol: str) -> pd.DataFrame:
        """Board meetings for financial results: meeting_date, announced."""
        names = [n for n, _, _ in self.aliases(symbol)]
        with self.engine.connect() as conn:
            rows = conn.execute(select(NseMeeting.meeting_date, NseMeeting.announced).where(
                NseMeeting.symbol.in_(names), NseMeeting.results.is_(True))
                .order_by(NseMeeting.meeting_date)).all()
        return pd.DataFrame(rows, columns=["meeting_date", "announced"]).drop_duplicates()

    def clear_cache(self) -> None:
        for k in ("_changes", "_fo_sessions"):
            self.__dict__.pop(k, None)
