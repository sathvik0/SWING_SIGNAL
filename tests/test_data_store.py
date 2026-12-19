import datetime as dt

from sqlalchemy import inspect

from tests.fixtures.synthetic import ohlcv_from_closes


def test_migration_creates_tables(engine):
    assert {"symbols", "prices", "update_runs", "alembic_version"} <= set(
        inspect(engine).get_table_names()
    )


def test_upsert_is_idempotent_and_overwrites(store):
    df = ohlcv_from_closes([100, 101, 102])
    assert store.upsert_prices("ABC", df) == 3
    assert store.upsert_prices("ABC", df) == 3
    loaded = store.load("ABC")
    assert len(loaded) == 3 and loaded["close"].tolist() == [100, 101, 102]

    revised = df.copy()
    revised.loc[revised.index[-1], "close"] = 105
    store.upsert_prices("ABC", revised.iloc[[-1]])
    assert store.load("ABC")["close"].iloc[-1] == 105


def test_symbol_dates_and_last_dates(store):
    df = ohlcv_from_closes([1, 2, 3], start="2024-01-01")
    store.upsert_prices("XYZ", df)
    info = store.symbol_info(["XYZ"])
    assert info.loc["XYZ", "first_date"] == dt.date(2024, 1, 1)
    assert store.last_dates(["XYZ", "NOPE"]) == {"XYZ": dt.date(2024, 1, 3), "NOPE": None}


def test_replace_prices(store):
    store.upsert_prices("ABC", ohlcv_from_closes([10, 11, 12, 13]))
    store.replace_prices("ABC", ohlcv_from_closes([5, 6]))
    assert store.load("ABC")["close"].tolist() == [5, 6]


def test_load_range_and_many(store):
    store.upsert_prices("A", ohlcv_from_closes([1, 2, 3, 4], start="2024-01-01"))
    store.upsert_prices("B", ohlcv_from_closes([9, 8], start="2024-01-01"))
    part = store.load("A", start=dt.date(2024, 1, 2), end=dt.date(2024, 1, 3))
    assert part["close"].tolist() == [2, 3]
    many = store.load_many(["A", "B", "C"])
    assert set(many) == {"A", "B"} and len(many["A"]) == 4
    assert store.load("C").empty


def test_get_symbols_by_universe_and_activity(store):
    store.upsert_symbols([
        {"symbol": "A", "universes": "nifty50,nifty500"},
        {"symbol": "B", "universes": "nifty500"},
        {"symbol": "C", "universes": "nifty500", "active": False},
        {"symbol": "^NSEI", "kind": "index"},
    ])
    assert store.get_symbols("nifty50") == ["A"]
    assert store.get_symbols("nifty500") == ["A", "B"]
    assert store.get_symbols("nifty500", active_only=False) == ["A", "B", "C"]
    assert store.get_symbols(kind="index") == ["^NSEI"]


def test_upsert_symbols_partial_update_keeps_other_fields(store):
    store.upsert_symbols([{"symbol": "A", "name": "Alpha", "industry": "IT"}])
    store.upsert_symbols([{"symbol": "A", "universes": "nifty50"}])
    info = store.symbol_info(["A"])
    assert info.loc["A", "industry"] == "IT" and info.loc["A", "universes"] == "nifty50"


def test_index_rebalance_removes_membership(store, tmp_path):
    from backend.data.universe import sync_universes_to_db

    (tmp_path / "nifty50.csv").write_text("Symbol\nAAA\nBBB\n")
    sync_universes_to_db(store, tmp_path)
    assert store.get_symbols("nifty50") == ["AAA", "BBB"]
    (tmp_path / "nifty50.csv").write_text("Symbol\nAAA\nCCC\n")  # BBB dropped, CCC added
    sync_universes_to_db(store, tmp_path)
    assert store.get_symbols("nifty50") == ["AAA", "CCC"]
    assert "BBB" in store.get_symbols(active_only=False)  # history kept
