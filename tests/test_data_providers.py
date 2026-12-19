import datetime as dt

import numpy as np
import pandas as pd
import pytest

from backend.data.providers.csv_local import CSVLocalProvider
from backend.data.providers.yfinance_provider import (
    YFinanceProvider,
    from_yahoo,
    normalise,
    split_frame,
    to_yahoo,
)
from backend.data.ratelimit import TokenBucket
from backend.data.universe import parse_universe_csv
from tests.fixtures.synthetic import ohlcv_from_closes


def yahoo_frame(tickers, n=3, missing=()):
    idx = pd.date_range("2024-01-01", periods=n, name="Date")
    fields = ["Open", "High", "Low", "Close", "Adj Close", "Volume", "Dividends", "Stock Splits"]
    cols = pd.MultiIndex.from_product([tickers, fields], names=["Ticker", "Price"])
    data = np.tile([100, 102, 99, 101, 100.5, 1e6, 0, 0], (n, len(tickers))).astype(float)
    df = pd.DataFrame(data, index=idx, columns=cols)
    for t in missing:
        df[t] = np.nan
    return df


def test_symbol_mapping():
    assert to_yahoo("M&M") == "M&M.NS" and to_yahoo("^NSEI") == "^NSEI"
    assert from_yahoo("TCS.NS") == "TCS"


def test_split_and_normalise():
    raw = yahoo_frame(["A.NS", "B.NS"])
    raw.loc[raw.index[1], ("B.NS", "Stock Splits")] = 2.0
    frames = split_frame(raw, ["A.NS", "B.NS"])
    df, splits = normalise(frames["B.NS"])
    assert list(df.columns) == ["open", "high", "low", "close", "adj_close", "volume"]
    assert splits.tolist() == [2.0]


def test_provider_batches_and_reports_missing():
    calls = []

    def fake_download(**kw):
        calls.append(kw)
        return yahoo_frame(kw["tickers"], missing=[t for t in kw["tickers"] if t == "DEAD.NS"])

    p = YFinanceProvider(requests_per_second=1000, batch_size=2, downloader=fake_download,
                         sleep=lambda s: None)
    res = p.fetch_daily(["A", "B", "DEAD"], dt.date(2024, 1, 1), dt.date(2024, 1, 3))
    assert len(calls) == 2 and calls[0]["end"] == "2024-01-04"  # exclusive end
    assert calls[0]["auto_adjust"] is False
    assert set(res.data) == {"A", "B"} and "DEAD" in res.errors


def test_provider_retries_then_gives_up():
    attempts = []

    def flaky(**kw):
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("reset")
        return yahoo_frame(kw["tickers"])

    sleeps = []
    p = YFinanceProvider(requests_per_second=1000, max_retries=4, downloader=flaky,
                         sleep=sleeps.append)
    assert "A" in p.fetch_daily(["A"], dt.date(2024, 1, 1)).data
    assert sleeps == [1.0, 2.0]  # exponential backoff

    def broken(**kw):
        raise TimeoutError("down")

    p = YFinanceProvider(requests_per_second=1000, max_retries=1, downloader=broken,
                         sleep=lambda s: None)
    res = p.fetch_daily(["A", "B"], dt.date(2024, 1, 1))
    assert not res.data and "TimeoutError" in res.errors["A"]


def test_csv_provider(tmp_path):
    df = ohlcv_from_closes([1, 2, 3], start="2024-01-01")
    df.drop(columns="adj_close").reset_index().to_csv(tmp_path / "ABC.csv", index=False)
    res = CSVLocalProvider(tmp_path).fetch_daily(["ABC", "MISSING"], dt.date(2024, 1, 2))
    assert res.data["ABC"]["close"].tolist() == [2, 3]
    assert "adj_close" in res.data["ABC"] and "MISSING" in res.errors


def test_token_bucket_waits():
    t = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s

    b = TokenBucket(2.0, capacity=1, clock=lambda: t[0], sleep=sleep)
    b.acquire()
    b.acquire()
    assert slept == [pytest.approx(0.5)]


def test_parse_universe_csv_nse_and_simple():
    nse = (
        "﻿Company Name,Industry,Symbol,Series,ISIN Code\n"
        "ABB India Ltd.,Capital Goods,ABB,EQ,INE117A01022\n"
        "Dup,Capital Goods,ABB,EQ,X\n"
        "Some Bond,Financial,XYZ,N1,Y\n"
    )
    m = parse_universe_csv(nse)
    assert [x.symbol for x in m] == ["ABB"] and m[0].industry == "Capital Goods"
    simple = parse_universe_csv("Symbol\nreliance\nTCS.NS\n")
    assert [x.symbol for x in simple] == ["RELIANCE", "TCS"]
    with pytest.raises(ValueError):
        parse_universe_csv("Name\nfoo\n")


@pytest.mark.network
def test_live_yfinance_smoke():
    res = YFinanceProvider().fetch_daily(["RELIANCE", "^NSEI"], dt.date.today() - dt.timedelta(30))
    assert {"RELIANCE", "^NSEI"} <= set(res.data)
