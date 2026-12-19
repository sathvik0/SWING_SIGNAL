"""Daily top picks: a deterministic 0-100 score per stock with at least one signal today.

No LLM is involved in picking or in any level. Each component is shown in the output so
the score can be checked by hand:

  edge        25  backtest expectancy (full period and out-of-sample) and profit factor
                  of the best strategy firing on the stock
  confluence  15  number of strategies with a positive backtest edge firing today
  hit_rate    10  historical hit rate of similar past signals vs the strategy's base rate
  sector      15  sector strength (members above their 200 DMA, median RS rank)
  rel_str     10  stock's 3- and 6-month relative strength rank vs the Nifty 500
  trend       10  close > 50 DMA > 200 DMA, near the 52-week high
  volume       5  volume vs 50-day average (trend setups)
  risk         5  stop distance between 1.5% and 8%, reward:risk to T1
  liquidity    5  20-day average turnover
  penalties       market below its 200 DMA (trend setups), stretched above the 20 EMA,
                  earnings within 7 days, strategy flagged for out-of-sample decay

"Ideal entry / exit" = the levels of the firing strategy with the best backtest edge.
"""

from __future__ import annotations

from typing import Any


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def strategy_edge(bt: dict | None) -> float | None:
    """Blended expectancy in R: mean of the full-period and out-of-sample values."""
    if not bt:
        return None
    full, oos = bt.get("expectancy_r"), bt.get("oos_expectancy_r")
    vals = [v for v in (full, oos) if v is not None]
    return sum(vals) / len(vals) if vals else None


def score_stock(
    sigs: list[dict], row: dict | None, sector: dict | None, market_bull: bool,
    earnings_days: int | None = None,
) -> dict[str, Any]:
    """Score one stock from its signals today (each carrying `backtest` and `hit_rate`)."""
    ranked = sorted(sigs, key=lambda s: -(strategy_edge(s.get("backtest")) or -9))
    best = ranked[0]
    edge_r = strategy_edge(best.get("backtest"))
    bt = best.get("backtest") or {}
    positive = [s for s in sigs if (strategy_edge(s.get("backtest")) or 0) > 0]
    comp: dict[str, float] = {}
    notes: list[str] = []

    pf = bt.get("profit_factor") or 0
    comp["edge"] = 20 * clamp((edge_r or 0) / 0.2) + 5 * clamp((pf - 1) / 0.5)
    comp["confluence"] = {0: 0, 1: 5, 2: 10}.get(len(positive), 15)

    hr = best.get("hit_rate") or {}
    base = bt.get("base_rate")
    if not hr.get("hidden") and hr.get("rate") is not None and base is not None:
        comp["hit_rate"] = 10 * clamp((hr["rate"] - base + 10) / 20)
    else:
        comp["hit_rate"] = 3.0

    if sector:
        comp["sector"] = 8 * clamp((sector.get("pct") or 0) / 100) + \
            7 * clamp(((sector.get("rs6") or 50) - 30) / 40)
    else:
        comp["sector"] = 7.0
    rs3, rs6 = (row or {}).get("rs3"), (row or {}).get("rs6")
    comp["rel_str"] = 10 * ((rs3 or 50) + (rs6 or 50)) / 200

    t = 0.0
    if row:
        t += 3 if (row.get("d50") or -1) > 0 else 0
        t += 3 if row.get("up") else 0
        t += 2 if (row.get("d200") or -1) > 0 else 0
        t += 2 if (row.get("hi52") or -100) >= -10 else 0
    comp["trend"] = t

    trend_setup = best["category"] == "trend" and best.get("entry_type") == "stop"
    vr = (row or {}).get("vr") or 0
    comp["volume"] = (5 if vr >= 1.5 else 3 if vr >= 1 else 1) if trend_setup else 3

    entry, stop = best["entry_trigger"], best["stop"]
    risk_pct = (entry - stop) / entry * 100 if entry else 99
    rr = (best.get("sizing") or {}).get("rr_target1")
    comp["risk"] = (3 if 1.5 <= risk_pct <= 8 else 1.5 if risk_pct <= 12 else 0) + \
        (2 if rr and rr >= 2 else 1 if rr and rr >= 1 else 0)
    to = (row or {}).get("to") or 0
    comp["liquidity"] = 5 if to >= 50 else 3 if to >= 20 else 1

    pen = 0.0
    if trend_setup and not market_bull:
        pen -= 10
        notes.append("Nifty 50 is below its 200 DMA (trend setups work worse)")
    if trend_setup and ((row or {}).get("e20") or 0) > 10:
        pen -= 5
        notes.append(f"stretched {row['e20']:.0f}% above the 20 EMA")
    if earnings_days is not None and 0 <= earnings_days <= 7:
        pen -= 5
        notes.append(f"earnings in {earnings_days} day(s)")
    if best.get("backtest", {}).get("oos_flag"):
        pen -= 3
        notes.append("strategy's out-of-sample results degraded")
    if edge_r is None:
        notes.append("strategy not backtested yet")
    elif edge_r <= 0:
        notes.append("best strategy has no positive backtest edge")
    comp["penalties"] = pen
    total = round(clamp(sum(comp.values()), 0, 100), 1)
    return {
        "score": total,
        "components": {k: round(v, 1) for k, v in comp.items()},
        "best": best,
        "strategies": [s["strategy"] for s in ranked],
        "positive_edge": len(positive),
        "risk_pct": round(risk_pct, 2),
        "flags": notes,
        "eligible": edge_r is not None and edge_r > 0,
    }


def top_picks(
    signals: list[dict], rows: dict[str, dict], sectors: dict[str, dict], market_bull: bool,
    earnings: dict[str, int | None] | None = None, n: int = 10,
) -> list[dict]:
    by_sym: dict[str, list[dict]] = {}
    for s in signals:
        by_sym.setdefault(s["ticker"], []).append(s)
    scored = []
    for sym, sigs in by_sym.items():
        row = rows.get(sym)
        sec = sectors.get((row or {}).get("sec") or sigs[0].get("sector") or "")
        res = score_stock(sigs, row, sec, market_bull, (earnings or {}).get(sym))
        scored.append({"symbol": sym, "name": sigs[0].get("name"),
                       "sector": (row or {}).get("sec") or sigs[0].get("sector"),
                       "sector_rank": (sec or {}).get("rank"), "sector_of": (sec or {}).get("of"),
                       "close": sigs[0].get("close"), "rs3": (row or {}).get("rs3"),
                       "rs6": (row or {}).get("rs6"), **res})
    scored.sort(key=lambda z: (not z["eligible"], -z["score"], z["symbol"]))
    for i, z in enumerate(scored):
        z["rank"] = i + 1
    return scored[:n] if n else scored
