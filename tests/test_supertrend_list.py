"""Daily Supertrend in the stock list and on the charts."""

import numpy as np
import pandas as pd
import pytest

from backend import indicators as ind
from backend.core.config import AppConfig
from backend.snapshot import chart_payload, supertrend_now


def bars(close):
    c = np.asarray(close, dtype=float)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1e6},
                        index=pd.bdate_range("2024-01-01", periods=len(c)))


# flat, a jump up that turns it green, then a slide that turns it red
UP = [100.0] * 30 + [120.0, 121.0, 122.0]
DOWN = [*UP, 90.0, 89.0]


@pytest.mark.parametrize("n,colour,days", [(31, 1, 1), (32, 1, 2), (33, 1, 3), (34, -1, 1),
                                           (35, -1, 2)])
def test_colour_and_days(n, colour, days):
    x = supertrend_now(bars(DOWN[:n]), AppConfig())
    assert (x["std"], x["stn"]) == (colour, days)
    assert (x["stl"] < DOWN[n - 1]) == (colour == 1)


def test_never_turned_or_too_short():
    x = supertrend_now(bars([100.0] * 30), AppConfig())
    assert x["std"] == -1 and x["stn"] is None
    assert supertrend_now(bars([100.0] * 5), AppConfig())["std"] is None


def test_it_uses_the_strategys_settings():
    df = bars(UP)
    wide = AppConfig(strategies={"supertrend": {"multiplier": 50}})
    assert supertrend_now(df, AppConfig())["std"] == 1 and supertrend_now(df, wide)["std"] == -1


def test_chart_line_matches_the_visible_bars_and_the_full_history():
    rng = np.random.default_rng(3)
    df = bars(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 700))))
    p = chart_payload(df, 300, AppConfig())
    st = ind.supertrend(df.high, df.low, df.close)
    assert len(p["st"]) == p["visible"] == 300
    assert [x[1] for x in p["st"]] == st["direction"].iloc[-300:].tolist()
    assert p["st"][0][0] == pytest.approx(st["line"].iloc[-300], abs=0.01)
    assert "st" not in chart_payload(df, 300)
