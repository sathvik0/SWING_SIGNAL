import datetime as dt
import json

import pandas as pd
import pytest
from sqlalchemy import select

from backend.core.config import DataConfig
from backend.core.models import UpdateRun
from backend.data.providers.base import DataProvider, FetchResult
from backend.data.updater import DataUpdater
from tests.fixtures.synthetic import random_walk

TODAY = dt.date(2024, 6, 28)


class FakeProvider(DataProvider):
    """Serves pre-built frames, sliced to the requested window; records calls."""

    name = "fake"

    def __init__(self, frames, errors=None, splits=None):
        self.frames = frames
        self.errors = errors or {}
        self.splits = splits or {}
        self.calls = []

    def fetch_daily(self, symbols, start, end=None):
        self.calls.append((tuple(symbols), start))
        res = FetchResult()
        for s in symbols:
            if s in self.errors:
                res.errors[s] = self.errors[s]
                continue
            df = self.frames.get(s)
            if df is None:
                res.errors[s] = "no data returned"
                continue
            win = df.loc[pd.Timestamp(start) : pd.Timestamp(end or TODAY)]
            if win.empty:
                res.errors[s] = "no data returned"
                continue
            res.data[s] = win
            if s in self.splits:
                res.splits[s] = self.splits[s]
        return res


def frame(seed, end=TODAY, n=300):
    df = random_walk(n, seed=seed)
    df.index = pd.bdate_range(end=end, periods=n, name="date")
    return df


CFG = DataConfig(history_years=1, incremental_overlap_days=10, inactive_after_days=21)


def test_initial_load_then_incremental(store):
    full = {"^NSEI": frame(0), "AAA": frame(1)}
    early = {k: v.loc[: "2024-06-14"] for k, v in full.items()}

    r1 = DataUpdater(FakeProvider(early), store, CFG, today=dt.date(2024, 6, 14)).update(["AAA"])
    assert sorted(r1.updated) == ["AAA", "^NSEI"] and not r1.failed
    n_first = len(store.load("AAA"))
    one_year_ago = dt.date(2024, 6, 14) - dt.timedelta(days=365)
    assert n_first == len(early["AAA"].loc[str(one_year_ago) :])  # 1 year window

    prov = FakeProvider(full)
    r2 = DataUpdater(prov, store, CFG, today=TODAY).update(["AAA"])
    assert sorted(r2.updated) == ["AAA", "^NSEI"] and not r2.resynced
    # incremental call starts `overlap` days before the last stored date
    assert prov.calls[0][1] == dt.date(2024, 6, 14) - dt.timedelta(days=10)
    assert store.load("AAA").index[-1] == pd.Timestamp(TODAY)
    assert len(store.load("AAA")) == n_first + 10  # 10 new business days


def test_revised_history_triggers_full_resync(store):
    base = {"^NSEI": frame(0), "AAA": frame(1)}
    DataUpdater(FakeProvider({k: v.loc[:"2024-06-14"] for k, v in base.items()}), store, CFG,
                today=dt.date(2024, 6, 14)).update(["AAA"])

    # A 1:2 split adjusts the whole history in the source
    split = base["AAA"].copy()
    for c in ["open", "high", "low", "close", "adj_close"]:
        split[c] = split[c] / 2
    r = DataUpdater(FakeProvider({"^NSEI": base["^NSEI"], "AAA": split}), store, CFG,
                    today=TODAY).update(["AAA"])
    assert r.resynced == ["AAA"]
    stored = store.load("AAA")
    assert stored["close"].iloc[0] == split.loc[stored.index[0], "close"]


def test_split_event_in_window_triggers_resync(store):
    data = {"^NSEI": frame(0), "AAA": frame(1)}
    DataUpdater(FakeProvider(data), store, CFG, today=TODAY).update(["AAA"])
    splits = {"AAA": pd.Series({pd.Timestamp(TODAY): 2.0})}
    r = DataUpdater(FakeProvider(data, splits=splits), store, CFG, today=TODAY).update(["AAA"])
    assert r.resynced == ["AAA"]


def test_failures_do_not_abort_and_are_recorded(store):
    prov = FakeProvider({"^NSEI": frame(0), "AAA": frame(1)}, errors={"BAD": "HTTP 404"})
    r = DataUpdater(prov, store, CFG, today=TODAY).update(["AAA", "BAD", "GONE"])
    assert "AAA" in r.updated
    assert set(r.failed) == {"BAD", "GONE"}
    assert store.symbol_info(["BAD"]).loc["BAD", "last_error"] == "HTTP 404"
    with store.engine.connect() as conn:
        run = conn.execute(select(UpdateRun)).one()
    assert run.symbols_failed == 2 and "BAD" in json.loads(run.errors)


def test_stale_symbol_marked_inactive_and_reactivated(store):
    stale = frame(2, end=dt.date(2024, 5, 1))
    data = {"^NSEI": frame(0), "AAA": frame(1), "OLD": stale}
    r = DataUpdater(FakeProvider(data), store, CFG, today=TODAY).update(["AAA", "OLD"])
    assert r.deactivated == ["OLD"]
    assert store.get_symbols(active_only=True) == ["AAA"]

    data["OLD"] = frame(2)  # trading resumed
    r = DataUpdater(FakeProvider(data), store, CFG, today=TODAY).update(["AAA", "OLD"])
    assert "OLD" in r.reactivated


def _unadjusted_split(df, on):
    out = df.copy()
    after = out.index >= pd.Timestamp(on)
    for c in ["open", "high", "low", "close", "adj_close"]:
        out.loc[after, c] = out.loc[after, c] / 2
    out.loc[after, "volume"] *= 2
    return out


def test_unadjusted_split_on_first_load_is_fixed_and_recorded(store):
    raw = _unadjusted_split(frame(1), "2024-03-01")
    DataUpdater(FakeProvider({"^NSEI": frame(0), "AAA": raw}), store, CFG, today=TODAY).update(
        ["AAA"]
    )
    stored = store.load("AAA")
    assert stored["close"].pct_change().abs().max() < 0.2
    an = store.load_anomalies("AAA")
    assert an["kind"].tolist() == ["auto_adjusted"] and an["value"].iloc[0] == 2.0


def test_unadjusted_split_in_incremental_window_forces_resync(store):
    clean = {"^NSEI": frame(0), "AAA": frame(1)}
    DataUpdater(FakeProvider({k: v.loc[:"2024-06-14"] for k, v in clean.items()}), store, CFG,
                today=dt.date(2024, 6, 14)).update(["AAA"])
    raw = _unadjusted_split(clean["AAA"], "2024-06-17")  # first new bar after stored data
    r = DataUpdater(FakeProvider({"^NSEI": clean["^NSEI"], "AAA": raw}), store, CFG,
                    today=TODAY).update(["AAA"])
    assert r.resynced == ["AAA"]
    stored = store.load("AAA")
    assert stored["close"].pct_change().abs().max() < 0.2
    assert stored["close"].iloc[-1] == pytest.approx(raw["close"].iloc[-1])


def test_last_complete_session_ist():
    from backend.data.updater import last_complete_session

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    assert last_complete_session(dt.datetime(2026, 12, 14, 9, 29, tzinfo=ist)) == dt.date(
        2026, 12, 13
    )
    assert last_complete_session(dt.datetime(2026, 12, 14, 16, 30, tzinfo=ist)) == dt.date(
        2026, 12, 14
    )


def test_unfinished_session_bar_is_not_stored(store):
    data = {"^NSEI": frame(0), "AAA": frame(1)}  # provider serves a bar dated TODAY
    yesterday = TODAY - dt.timedelta(days=1)
    DataUpdater(FakeProvider(data), store, CFG, today=yesterday).update(["AAA"])
    assert store.load("AAA").index[-1] < pd.Timestamp(TODAY)
