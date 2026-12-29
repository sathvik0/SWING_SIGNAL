"""What price and futures open interest (OI) did together on a day.

  long buildup    price up,   OI up     new positions while the price rises
  short buildup   price down, OI up     new positions while the price falls
  short covering  price up,   OI down   positions closed while the price rises
  long unwinding  price down, OI down   positions closed while the price falls
  neutral         either move is tiny

The names are market convention. OI has a buyer and a seller for every contract, so they
describe what happened, not who did it. Days without OI data have no tag.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TAGS = ("long_buildup", "short_buildup", "short_covering", "long_unwinding", "neutral")


def oi_tag(price_chg_pct: pd.Series, oi_chg_pct: pd.Series, min_price_pct: float = 0.5,
           min_oi_pct: float = 1.0) -> pd.Series:
    """One tag per day; None where the price or OI change is not known."""
    p, o = price_chg_pct, oi_chg_pct
    known = p.notna() & o.notna()
    tiny = (p.abs() < min_price_pct) | (o.abs() < min_oi_pct)
    out = np.select(
        [~known, tiny, (p > 0) & (o > 0), (p < 0) & (o > 0), (p > 0) & (o < 0)],
        ["", "neutral", "long_buildup", "short_buildup", "short_covering"], "long_unwinding")
    return pd.Series(out, index=p.index, dtype=object).where(known, None)


def streak(tag: pd.Series) -> int:
    """How many days in a row the last tag has held."""
    if tag.empty or tag.iloc[-1] is None:
        return 0
    same = (tag == tag.iloc[-1]).to_numpy()[::-1]
    return int(len(same) if same.all() else np.argmin(same))
