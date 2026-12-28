"""What data is loaded, and where the gaps are: feeds the Data coverage page."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd
from sqlalchemy import text

from backend.core.config import AppConfig
from backend.data.fno_store import FnoStore
from backend.data.fno_updater import FnoUpdater
from backend.data.providers.nse_archive import SOURCE_LABEL, SOURCES
from backend.data.store import PriceStore

GAP = ("missing", "error", "pending")
MAX_GAPS = 400


def build_coverage(store: PriceStore, cfg: AppConfig,
                   now: dt.datetime | None = None) -> dict[str, Any]:
    fno = FnoStore(store.engine)
    up = FnoUpdater(store, cfg, now=now)
    target = up.days()
    start, end = target[-1], up.last_day
    files = fno.files()
    files = files[(files["date"] >= start) & (files["date"] <= end)]
    sources, grid, gaps = [], {}, []

    def add(key: str, label: str, provider: str, ok: set, bad: pd.DataFrame, absent: set) -> None:
        years: dict[str, dict[str, int]] = {}
        for name, days in (("ok", ok), ("gap", set(bad["date"])), ("todo", absent)):
            for d in days:
                y = years.setdefault(str(d.year), {"ok": 0, "gap": 0, "todo": 0})
                y[name] += 1
        grid[key] = years
        known = len(ok) + len(bad)
        sources.append({
            "key": key, "label": label, "provider": provider, "ok": len(ok), "gaps": len(bad),
            "waiting": int((bad["status"] == "pending").sum()), "not_loaded": len(absent),
            "pct": round(100 * len(ok) / known, 1) if known else None,
            "first": str(min(ok)) if ok else None, "last": str(max(ok)) if ok else None,
        })
        gaps.extend({"date": str(g.date), "source": key, "status": g.status, "detail": g.detail}
                    for g in bad.itertuples())

    for s in SOURCES:
        f = files[files["source"] == s]
        add(s, SOURCE_LABEL[s], "NSE", set(f[f["status"] == "ok"]["date"]),
            f[f["status"].isin(GAP)], set(target) - set(f["date"]))

    # index series from Yahoo, checked against the days NSE was really open
    sessions = set(files[(files["source"] == "bundle") & (files["status"] == "ok")]["date"])
    for sym, label in ((cfg.data.index_symbol, "Nifty 50 index"),
                       (cfg.fno.vix_symbol, "India VIX")):
        have = {d.date() for d in store.load(sym).index if start <= d.date() <= end}
        lost = sorted(sessions - have)
        bad = pd.DataFrame({"date": lost, "status": "missing",
                            "detail": "Yahoo has no bar for this trading day"},
                           columns=["date", "status", "detail"])
        if have:
            add(sym, label, "Yahoo", have & (sessions or have), bad, set())
        else:
            add(sym, label, "Yahoo", set(), bad.iloc[:0], sessions)

    gaps.sort(key=lambda g: (g["date"], g["source"]), reverse=True)
    manual = files[files["origin"] == "manual"]
    return {
        "built": (now or dt.datetime.now(dt.UTC)).strftime("%Y-%m-%d %H:%M UTC"),
        "from": str(start), "to": str(end), "sources": sources, "grid": grid,
        "gaps": gaps[:MAX_GAPS], "gaps_total": len(gaps), "manual_files": len(manual),
        "fno": _members(fno), "stocks": _stock_gaps(store, fno),
        "actions": _actions(store, fno),
    }


def _members(fno: FnoStore, sessions_back: int = 60) -> dict[str, Any]:
    """The latest F&O list and who joined or left over the last ~3 months."""
    m = fno.membership()
    if m.empty:
        return {"date": None, "count": 0, "ever": 0, "since": None, "joined": [], "left": []}
    then = m.iloc[max(0, len(m) - 1 - sessions_back)]
    latest = m.iloc[-1]
    return {"date": str(m.index[-1].date()), "count": int(latest.sum()), "ever": m.shape[1],
            "since": str(then.name.date()),
            "joined": sorted(m.columns[latest & ~then]), "left": sorted(m.columns[~latest & then])}


def _stock_gaps(store: PriceStore, fno: FnoStore, top: int = 25) -> list[dict]:
    """F&O stocks with a futures row but no cash price or delivery figure that day, on days
    when the file itself was loaded."""
    q = text("""
        SELECT m.symbol,
               SUM(CASE WHEN fb.date IS NOT NULL AND c.symbol IS NULL THEN 1 ELSE 0 END) AS price,
               SUM(CASE WHEN fd.date IS NOT NULL AND d.symbol IS NULL THEN 1 ELSE 0 END) AS deliv,
               COUNT(*) AS days
        FROM fno_members m
        LEFT JOIN nse_files fb ON fb.source = 'bundle' AND fb.status = 'ok' AND fb.date = m.date
        LEFT JOIN nse_files fd ON fd.source = 'delivery' AND fd.status = 'ok' AND fd.date = m.date
        LEFT JOIN nse_cash c ON c.symbol = m.symbol AND c.date = m.date
        LEFT JOIN nse_delivery d ON d.symbol = m.symbol AND d.date = m.date
        GROUP BY m.symbol""")
    with store.engine.connect() as conn:
        rows = conn.execute(q).all()
    out = [{"symbol": s, "no_price": int(p or 0), "no_delivery": int(d or 0), "days": int(n)}
           for s, p, d, n in rows if p or d]
    return sorted(out, key=lambda x: -(x["no_price"] + x["no_delivery"]))[:top]


def _actions(store: PriceStore, fno: FnoStore) -> dict[str, Any]:
    """Splits and bonuses of F&O stocks: announced and confirmed by the price, detected
    although NSE never listed them, or announced but not confirmed."""
    q = text("""SELECT DISTINCT symbol, ex_date, purpose, factor FROM nse_actions
                WHERE factor IS NOT NULL AND symbol IN (SELECT DISTINCT symbol FROM fno_members)
                ORDER BY ex_date DESC""")
    with store.engine.connect() as conn:
        d = pd.DataFrame(conn.execute(q).all(), columns=["symbol", "ex_date", "purpose", "factor"])
    names = {fno.canonical(s, dt.date.today()) for s in fno.ever_members()}
    detected = []
    for s in sorted(names):
        t = fno.split_table(s)
        detected += [{"symbol": s, "ex_date": str(ex.date()), "factor": round(f, 3)}
                     for ex, f in t.loc[t["source"] == "detected", "factor"].items()]
    d["ex_date"] = pd.to_datetime(d["ex_date"])
    last = store_last_cash(store)
    ok, bad = 0, []
    d = d.assign(symbol=[fno.canonical(s, x.date())
                         for s, x in zip(d["symbol"], d["ex_date"], strict=True)])
    for sym, g in d.groupby("symbol"):
        good = fno.split_factors(str(sym)).index
        for ex in g["ex_date"].unique():
            if last is None or ex > last:
                continue  # still to come
            if any(abs((x - ex).days) <= 10 for x in good):
                ok += 1
            else:
                row = g[g["ex_date"] == ex].iloc[0]
                bad.append({"symbol": sym, "ex_date": str(ex.date()), "purpose": row["purpose"]})
    return {"confirmed": ok, "detected": detected,
            "unconfirmed": sorted(bad, key=lambda x: x["ex_date"], reverse=True)}


def store_last_cash(store: PriceStore) -> pd.Timestamp | None:
    with store.engine.connect() as conn:
        d = conn.execute(text("SELECT MAX(date) FROM nse_files WHERE source='bundle' "
                              "AND status='ok'")).scalar()
    return pd.Timestamp(d) if d else None
