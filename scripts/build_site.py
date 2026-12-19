"""Build the static GitHub Pages snapshot (docs/index.html) from the local database.

    python -m backend.data.cli update --universe nifty500
    python scripts/build_site.py

The page is a read-only preview of the data layer: market regime, indicator snapshot,
sector breadth and data quality. It contains no trade signals.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import indicators as ind  # noqa: E402
from backend.core.config import get_config  # noqa: E402
from backend.core.db import get_engine  # noqa: E402
from backend.data.store import PriceStore  # noqa: E402
from backend.strategies.registry import load_strategies  # noqa: E402
from backend.strategies.runner import scan_universe  # noqa: E402

TEMPLATE = ROOT / "scripts" / "site_template.html"
OUT = ROOT / "docs" / "index.html"


def r(x, nd=2):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


INFO_KEYS = ("number", "key", "name", "category", "rules")


def setups_payload(store: PriceStore, cfg) -> dict:
    strategies = load_strategies(cfg.strategies)
    results = scan_universe(store, cfg, strategies, universe="nifty500")
    signals = [r.to_dict() for r in results]
    return {
        "date": signals[0]["date"] if signals else None,
        "strategies": [
            {k: v for k, v in s.info().items() if k in INFO_KEYS}
            for s in strategies
        ],
        "sizing": cfg.sizing.model_dump(),
        "signals": signals,
    }


def main() -> None:
    cfg = get_config()
    store = PriceStore(get_engine())
    idx_sym = cfg.data.index_symbol

    nifty = store.load(idx_sym)
    if nifty.empty:
        raise SystemExit("no index data; run the updater first")
    c = nifty.close
    ema20, sma50, sma200 = ind.ema(c, 20), ind.sma(c, 50), ind.sma(c, 200)
    tail = nifty.index[-500:]
    ts = lambda d: d.strftime("%Y-%m-%d")  # noqa: E731
    chart = {
        "candles": [
            {"time": ts(d), "open": r(o), "high": r(h), "low": r(lo), "close": r(c)}
            for d, o, h, lo, c in zip(
                tail, *(nifty.loc[tail, k] for k in ["open", "high", "low", "close"]), strict=True
            )
        ],
        **{
            name: [{"time": ts(d), "value": r(v)} for d, v in s.loc[tail].dropna().items()]
            for name, s in [("ema20", ema20), ("sma50", sma50), ("sma200", sma200)]
        },
    }
    last = nifty.index[-1]
    regime = {
        "date": ts(last),
        "close": r(nifty.close.iloc[-1]),
        "sma200": r(sma200.iloc[-1]),
        "dist200": r(ind.pct_from(nifty.close, sma200).iloc[-1]),
        "above": bool(nifty.close.iloc[-1] > sma200.iloc[-1]),
        "chg1d": r(ind.rate_of_change(nifty.close, 1).iloc[-1]),
    }

    info = store.symbol_info()
    eq = info[info["kind"] == "equity"]
    n500 = [s for s in eq.index if "nifty500" in (eq.loc[s, "universes"] or "").split(",")]
    data = store.load_many(n500)
    rows, rs3, rs6 = [], {}, {}
    for sym, df in data.items():
        if len(df) < 60 or df.index[-1] < last - pd.Timedelta(days=10):
            continue
        d = ind.add_standard_indicators(df, nifty.close)
        x = d.iloc[-1]
        rs3[sym], rs6[sym] = x.get("rs63"), x.get("rs126")
        rows.append({
            "s": sym,
            "n": eq.loc[sym, "name"],
            "sec": eq.loc[sym, "industry"],
            "n50": "nifty50" in (eq.loc[sym, "universes"] or ""),
            "c": r(x.close),
            "d1": r(ind.rate_of_change(df.close, 1).iloc[-1]),
            "d200": r(x.dist200, 1),
            "r2": r(x.rsi2, 1),
            "r14": r(x.rsi14, 1),
            "atr": r(x.atr_pct),
            "vr": r(x.vol_ratio50),
            "to": r(x.turnover20 / 1e7, 1),  # ₹ crore
            "hi52": r(ind.pct_from(df.close, ind.rolling_high(df.high, 252)).iloc[-1], 1),
        })
    rk3 = ind.percentile_rank(pd.Series(rs3, dtype=float))
    rk6 = ind.percentile_rank(pd.Series(rs6, dtype=float))
    for row in rows:
        row["rs3"] = r(rk3.get(row["s"]), 0)
        row["rs6"] = r(rk6.get(row["s"]), 0)

    sectors: dict[str, list[int]] = {}
    for row in rows:
        if row["d200"] is not None:
            sectors.setdefault(row["sec"] or "Other", []).append(row["d200"] > 0)
    breadth = sorted(
        ({"sec": k, "n": len(v), "pct": round(100 * sum(v) / len(v))} for k, v in sectors.items()),
        key=lambda z: -z["pct"],
    )
    all_above = [row["d200"] > 0 for row in rows if row["d200"] is not None]

    an = store.load_anomalies()
    anomalies = [
        {"s": a.symbol, "date": str(a.date), "kind": a.kind, "value": r(a.value, 3)}
        for a in an.itertuples()
    ]
    missing = sorted(set(n500) - set(data))
    with get_engine().connect() as conn:
        n_bars = conn.exec_driver_sql("select count(*) from prices").scalar()

    payload = {
        "built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "regime": regime,
        "chart": chart,
        "rows": rows,
        "breadth": breadth,
        "breadth_all": round(100 * sum(all_above) / max(1, len(all_above))),
        "coverage": {
            "symbols": len(data),
            "bars": n_bars,
            "first": str(eq["first_date"].dropna().min()),
            "last": ts(last),
            "missing": missing,
        },
        "anomalies": anomalies,
        "setups": setups_payload(store, cfg),
    }
    html = TEMPLATE.read_text(encoding="utf-8").replace(
        "/*__DATA__*/null", json.dumps(payload, separators=(",", ":"), default=str)
    )
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    (OUT.parent / ".nojekyll").touch()
    print(f"wrote {OUT} ({len(html) / 1024:.0f} KB, {len(rows)} stocks)")


if __name__ == "__main__":
    main()
