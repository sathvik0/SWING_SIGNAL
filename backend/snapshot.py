"""Market snapshot for the latest session: regime, per-stock indicator rows, sector strength,
data coverage, and per-stock chart payloads. Everything here is computed, never estimated."""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

from backend import indicators as ind
from backend.core.config import AppConfig
from backend.data.store import PriceStore
from backend.strategies.s18_supertrend import SupertrendFlip


def r(x, nd: int = 2):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, nd)


def ts(d) -> str:
    return pd.Timestamp(d).strftime("%Y-%m-%d")


def supertrend_of(df: pd.DataFrame, cfg: AppConfig) -> pd.DataFrame:
    """Daily Supertrend with the settings of strategy 18."""
    p = {**SupertrendFlip.default_params, **(cfg.strategies.get(SupertrendFlip.key) or {})}
    return ind.supertrend(df["high"], df["low"], df["close"], int(p["atr_period"]),
                          float(p["multiplier"]))


def supertrend_now(df: pd.DataFrame, cfg: AppConfig) -> dict[str, Any]:
    """std: 1 = green (up), -1 = red (down). stl: the line. stn: trading days in this
    colour, 1 = it turned on the latest day; None if it has never changed colour."""
    st = supertrend_of(df, cfg)
    d = st["direction"].to_numpy()
    if not len(d) or d[-1] == 0:
        return {"std": None, "stl": None, "stn": None}
    turns = [i for i in range(1, len(d)) if d[i] != d[i - 1] and d[i - 1] != 0]
    return {"std": int(d[-1]), "stl": r(st["line"].iloc[-1]),
            "stn": len(d) - turns[-1] if turns else None}


def chart_payload(df: pd.DataFrame, bars: int = 300,
                  cfg: AppConfig | None = None) -> dict[str, Any]:
    """Daily bars as compact rows [date, open, high, low, close, volume] (last `bars`
    sessions). Moving averages are drawn by the browser from these candles; it is fed
    `warmup` extra sessions so the 200-day line starts at the first visible bar."""
    warm = 200
    tail = df.iloc[-(bars + warm):]
    rows = [[ts(d), r(o), r(h), r(lo), r(c), int(v) if not pd.isna(v) else 0]
            for d, o, h, lo, c, v in zip(tail.index, tail["open"], tail["high"], tail["low"],
                                         tail["close"], tail["volume"], strict=True)]
    out = {"bars": rows, "visible": min(bars, len(rows))}
    if cfg:  # Supertrend needs the whole history, so it is worked out here: [line, direction]
        st = supertrend_of(df, cfg).iloc[-out["visible"]:]
        out["st"] = [[r(v), int(d)] for v, d in zip(st["line"], st["direction"], strict=True)]
    return out


def regime(bench: pd.DataFrame) -> dict[str, Any]:
    c = bench["close"]
    sma200 = ind.sma(c, 200)
    return {
        "date": ts(bench.index[-1]),
        "close": r(c.iloc[-1]),
        "sma200": r(sma200.iloc[-1]),
        "dist200": r(ind.pct_from(c, sma200).iloc[-1]),
        "above": bool(c.iloc[-1] > sma200.iloc[-1]),
        "chg1d": r(ind.rate_of_change(c, 1).iloc[-1]),
        "chg1m": r(ind.rate_of_change(c, 21).iloc[-1]),
    }


def stock_rows(
    store: PriceStore, cfg: AppConfig, universe: str = "nifty500",
) -> tuple[list[dict], dict[str, pd.DataFrame]]:
    """One row of indicators per stock with a bar on the latest session."""
    bench = store.load(cfg.data.index_symbol)["close"]
    last = bench.index[-1]
    info = store.symbol_info()
    syms = store.get_symbols(universe)
    data = {s: d for s, d in store.load_many(syms).items()
            if len(d) >= 60 and d.index[-1] >= last - pd.Timedelta(days=10)}
    rows, rs3, rs6 = [], {}, {}
    for sym, df in data.items():
        d = ind.add_standard_indicators(df, bench)
        x = d.iloc[-1]
        rs3[sym], rs6[sym] = x.get("rs63"), x.get("rs126")
        uni = (info.loc[sym, "universes"] if sym in info.index else "") or ""
        rows.append({
            "s": sym,
            "n": info.loc[sym, "name"] if sym in info.index else sym,
            "sec": (info.loc[sym, "industry"] if sym in info.index else None) or "Other",
            "n50": "nifty50" in uni.split(","),
            "n100": "nifty100" in uni.split(","),
            "c": r(x.close),
            "d1": r(ind.rate_of_change(df["close"], 1).iloc[-1]),
            "m1": r(ind.rate_of_change(df["close"], 21).iloc[-1], 1),
            "d200": r(x.dist200, 1),
            "d50": r((x.close / x.sma50 - 1) * 100, 1),
            "e20": r((x.close / x.ema20 - 1) * 100, 1),
            "up": bool(x.close > x.sma50 > x.sma200),
            "r2": r(x.rsi2, 1),
            "r14": r(x.rsi14, 1),
            "atr": r(x.atr_pct),
            "vr": r(x.vol_ratio50),
            "to": r(x.turnover20 / 1e7, 1),  # ₹ crore
            "hi52": r(ind.pct_from(df["close"], ind.rolling_high(df["high"], 252)).iloc[-1], 1),
            **supertrend_now(df, cfg),
        })
    rk3 = ind.percentile_rank(pd.Series(rs3, dtype=float))
    rk6 = ind.percentile_rank(pd.Series(rs6, dtype=float))
    for row in rows:
        row["rs3"] = r(rk3.get(row["s"]), 0)
        row["rs6"] = r(rk6.get(row["s"]), 0)
    return rows, data


def sector_stats(rows: list[dict], min_members: int = 3) -> list[dict]:
    """Sector strength = mean of (% of members above their 200 DMA) and (median 6-month RS
    rank of members). Both 0-100, so the score is 0-100."""
    df = pd.DataFrame(rows)
    if df.empty:
        return []
    out = []
    for sec, g in df.groupby("sec"):
        above = (g["d200"] > 0).mean() * 100
        med_rs = g["rs6"].median()
        out.append({
            "sec": sec, "n": int(len(g)), "pct": round(above), "rs6": r(med_rs, 0),
            "m1": r(g["m1"].median(), 1), "d1": r(g["d1"].median()),
            "score": r((above + (med_rs if not pd.isna(med_rs) else 50)) / 2, 0),
        })
    out.sort(key=lambda z: -(z["score"] or 0))
    ranked = [z for z in out if z["n"] >= min_members]
    for i, z in enumerate(ranked):
        z["rank"] = i + 1
    for z in out:
        z["of"] = len(ranked)
    return out


def coverage(store: PriceStore, cfg: AppConfig, n_loaded: int, universe: str) -> dict:
    info = store.symbol_info()
    eq = info[info["kind"] == "equity"]
    members = store.get_symbols(universe)
    with store.engine.connect() as conn:
        n_bars = conn.exec_driver_sql("select count(*) from prices").scalar()
    loaded = set(store.load_many(members).keys())
    return {
        "symbols": n_loaded,
        "bars": int(n_bars or 0),
        "first": str(eq["first_date"].dropna().min()),
        "missing": sorted(set(members) - loaded),
    }


def anomalies(store: PriceStore) -> list[dict]:
    an = store.load_anomalies()
    return [{"s": a.symbol, "date": str(a.date), "kind": a.kind, "value": r(a.value, 3)}
            for a in an.itertuples()]
