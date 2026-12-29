"""The futures strategies' part of the daily snapshot: signals, strategy cards, reports.

Kept apart from the share strategies: they are tested on futures, for a different period,
with a different account size, so the two kinds are never ranked against each other."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from backend.backtest.fno_report import futures_strategies, load_trades, run_all
from backend.core.config import AppConfig
from backend.data.store import PriceStore
from backend.fno_scan import scan_fno
from backend.stats.hitrate import hit_rate, prepare
from backend.strategies.fno_base import FnoStrategy


@dataclass
class FuturesSection:
    status: dict[str, Any] = field(default_factory=dict)
    watch: dict[str, Any] | None = None
    signals: list[dict] = field(default_factory=list)
    cards: list[dict] = field(default_factory=list)
    reports: dict[str, dict] = field(default_factory=dict)
    trades: dict[str, pd.DataFrame] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)


def summary(rep: dict | None, side: str = "all") -> dict | None:
    """The default holding period in the shape the other strategies use. "is" = tuning
    years, "oos" = validation years; the final test is not in here."""
    if not rep:
        return None
    s = rep["profiles"][rep["default_hold"]]["sides"][side]
    b, t, v, pf = s["both"], s["tuning"], s["validation"], s["portfolio"]["both"]
    return {
        **{k: b.get(k) for k in ("trades", "trades_per_year", "win_rate", "expectancy_r",
                                 "expectancy_pct", "profit_factor", "avg_hold_days", "ci")},
        "enough": bool(b["enough"] and v["enough"]),  # both periods need the trades
        "max_drawdown_pct": pf["max_drawdown_pct"], "cagr_pct": pf["cagr_pct"],
        "is_expectancy_r": t.get("expectancy_r"), "oos_expectancy_r": v.get("expectancy_r"),
        "oos_profit_factor": v.get("profit_factor"), "oos_flag": None,
        "base_rate": b.get("target_rate"), "start": rep["start"], "end": rep["validation_end"],
        "tune_end": rep["tune_end"],
        "kind": "futures", "outdated": bool(rep.get("outdated")),
    }


def by_side(profile: dict) -> dict[str, dict]:
    """The two test periods of one holding period, per direction."""
    out = {}
    for side in ("long", "short"):
        t, v = (profile["sides"][side][p] for p in ("tuning", "validation"))
        out[side] = {"tuning_r": t.get("expectancy_r"), "validation_r": v.get("expectancy_r"),
                     "trades": t["trades"] + v["trades"], "enough": v["enough"]}
    return out


def _hit(strat: FnoStrategy, prepared: pd.DataFrame, sig: dict) -> dict:
    side = 1 if sig["direction"] == "long" else -1
    same = prepared[prepared["side"] == side] if len(prepared) else prepared
    out = hit_rate(same, sig["features"], sig["date"], "trend", "trend")
    h = strat.futures.holding["swing"]
    return {**out, "outcome": f"reached the target within {h.max_days} trading days, "
                              "before the stop"}


def build_section(store: PriceStore, cfg: AppConfig, force: bool = False) -> FuturesSection:
    strats = futures_strategies(cfg)
    out = FuturesSection(names={s.key: s.name for s in strats})
    out.reports = run_all(store, cfg, strats, force)
    scan = scan_fno(store, cfg, strats)
    out.status = {k: scan[k] for k in ("date", "ban_date", "deliv_date")}
    out.watch = scan["watch"]
    by_key = {s.key: s for s in strats}
    prepared = {k: prepare(load_trades(cfg, k)) for k in by_key}
    for d in scan["signals"]:
        s, rep = by_key[d["strategy"]], out.reports.get(d["strategy"])
        out.signals.append({
            **d, "strategy_name": s.name, "number": s.number,
            "backtest": summary(rep, d["direction"]), "hit_rate": _hit(s, prepared[s.key], d),
        })
    out.trades = {k: t for k, t in prepared.items() if len(t)}
    for s in strats:
        rep = out.reports.get(s.key)
        info = s.info()
        card = {k: info[k] for k in ("number", "key", "name", "category", "market", "description",
                                     "rules", "params", "exit_plan")}
        out.cards.append({
            **card, "rank": None, "monte_carlo": None, "backtest": summary(rep),
            "signals_today": sum(x["strategy"] == s.key for x in out.signals),
            "sides": {k: summary(rep, k) for k in ("long", "short")} if rep else None,
            "holds": {k: by_side(p) for k, p in rep["profiles"].items()} if rep else None,
            "equity_curve": rep["profiles"][rep["default_hold"]]["sides"]["all"]["portfolio"]
            ["both"]["equity_curve"] if rep else [],
        })
    return out


def past_trades(section: FuturesSection, want: set[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for k, t in section.trades.items():
        for x in t[t["symbol"].isin(want)].itertuples():
            out.setdefault(x.symbol, []).append({
                "strategy": k, "name": section.names[k],
                "direction": "long" if x.side > 0 else "short",
                "signal_date": x.signal_date, "entry_date": x.entry_date,
                "exit_date": x.exit_date, "entry": round(x.entry, 2), "exit": round(x.exit, 2),
                "ret_pct": round(x.ret_pct, 2), "r": round(x.r, 2),
                "exit_reason": x.exit_reason, "win": bool(x.win),
            })
    return out
