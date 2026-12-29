"""Daily end-of-day pipeline:

  1. refresh prices (incremental)            4. scan all strategies, attach hit rates
  2. backtest every strategy (cached weekly)  5. score top picks (deterministic)
  3. market snapshot, sector strength         6. optional AI commentary, then write JSON

Output: data/snapshot/*.json, read by the API and exported as the static website.

    python -m backend.pipeline [--no-update] [--backtest auto|force|skip] [--no-llm]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd

from backend import picks as picks_module
from backend.backtest import confirm
from backend.backtest.data import load_backtest_data
from backend.backtest.report import load_all_reports, load_trades, rank_key, run_all
from backend.core.config import AppConfig, get_config
from backend.data.store import PriceStore
from backend.fno_scan import tag_signals
from backend.futures_section import build_section, past_trades
from backend.llm import commentary
from backend.picks import top_picks
from backend.snapshot import anomalies, chart_payload, coverage, r, regime, sector_stats, stock_rows
from backend.stats.hitrate import hit_rate, outcome_column, prepare
from backend.strategies.registry import load_strategies
from backend.strategies.runner import latest_session, scan_universe

log = logging.getLogger(__name__)
INFO_KEYS = ("number", "key", "name", "category", "market", "description", "rules", "params",
             "exit_plan")


def snapshot_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/snapshot")
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), default=str), encoding="utf-8")
    tmp.replace(path)


def bt_summary(rep: dict | None, strat) -> dict | None:
    """Compact backtest stats attached to each signal / strategy card."""
    if not rep:
        return None
    f, o, i = rep.get("full", {}), rep.get("out_of_sample", {}), rep.get("in_sample", {})
    col, _ = outcome_column(strat.category, strat.exit_plan().kind)
    base = f.get("t1_hit_rate") if col == "hit_t1" else f.get("win_rate")
    return {
        "trades": f.get("trades"), "trades_per_year": f.get("trades_per_year"),
        "win_rate": f.get("win_rate"), "expectancy_r": f.get("expectancy_r"),
        "expectancy_pct": f.get("expectancy_pct"), "profit_factor": f.get("profit_factor"),
        "max_drawdown_pct": f.get("max_drawdown_pct"), "cagr_pct": f.get("cagr_pct"),
        "avg_hold_days": f.get("avg_hold_days"),
        "is_expectancy_r": i.get("expectancy_r"), "oos_expectancy_r": o.get("expectancy_r"),
        "oos_profit_factor": o.get("profit_factor"), "oos_flag": rep.get("oos_flag"),
        "base_rate": base, "start": rep.get("start"), "end": rep.get("end"),
    }


def mc_brief(mc: dict | None) -> dict | None:
    y = (mc or {}).get("one_year")
    if not y:
        return None
    return {"ret_p5": y["return_pct"]["p5"], "ret_p50": y["return_pct"]["p50"],
            "ret_p95": y["return_pct"]["p95"], "dd_p5": y["max_dd_pct"]["p5"],
            "prob_losing_year_pct": y["prob_losing_year_pct"]}


def run_daily(
    cfg: AppConfig, store: PriceStore, update: bool = True, backtest: str = "auto",
    llm: bool = True, stock_files: str = "signals", events: bool = True,
    intraday: str | None = "auto",
) -> dict[str, Any]:
    t0 = time.time()
    universe = cfg.data.universe
    out = snapshot_dir(cfg)
    strategies = load_strategies(cfg.strategies, "cash")
    by_key = {s.key: s for s in strategies}

    if update:
        from backend.core.db import upgrade_db
        from backend.data.providers import make_provider
        from backend.data.universe import load_universe, sync_universes_to_db
        from backend.data.updater import DataUpdater

        upgrade_db(store.engine)
        udir = cfg.path(cfg.data.universes_dir)
        sync_universes_to_db(store, udir)
        symbols = [m.symbol for m in load_universe(udir, universe)]
        if cfg.fno.enabled:  # F&O stocks outside the index, and India VIX
            symbols = list(dict.fromkeys(
                [*symbols, *store.get_symbols("fno"), cfg.fno.vix_symbol]))
        rep = DataUpdater(make_provider(cfg), store, cfg.data).update(symbols, universe)
        log.info("data update: %s", rep.summary())

    # ---- backtests (cache is keyed on params + costs + data week)
    if backtest != "skip":
        data = load_backtest_data(store, cfg, universe)
        reports = run_all(cfg, data, strategies, force=(backtest == "force"))
        del data
    else:
        reports = load_all_reports(cfg)
    summaries = {k: bt_summary(reports.get(k), s) for k, s in by_key.items()}
    prepared = {k: prepare(load_trades(cfg, k)) for k in by_key if k in reports}

    # ---- market snapshot
    bench_df = store.load(cfg.data.index_symbol)
    reg = regime(bench_df)
    rows, data_by_sym = stock_rows(store, cfg, universe)
    rows_by = {row["s"]: row for row in rows}
    sectors = sector_stats(rows)
    sectors_by = {s["sec"]: s for s in sectors}

    # ---- signals + hit rates
    signals = []
    for res in scan_universe(store, cfg, strategies, universe):
        d = res.to_dict()
        strat = by_key[d["strategy"]]
        d["strategy_name"] = strat.name
        d["number"] = strat.number
        d["backtest"] = summaries.get(d["strategy"])
        d["hit_rate"] = hit_rate(prepared.get(d["strategy"]), d["features"], d["date"],
                                 strat.category, strat.exit_plan().kind)
        signals.append(d)
    signals.sort(key=lambda s: (s["number"], s["ticker"]))

    # ---- Monte Carlo per strategy (cached on the backtest cache key + sizing)
    if cfg.ml.monte_carlo:
        from backend.backtest.montecarlo import cached_monte_carlo

        for k, rep in reports.items():
            t = prepared.get(k)
            if t is not None and not t.empty:
                rep["monte_carlo"] = cached_monte_carlo(cfg, rep, t)

    # ---- phase 2: ML probability (shown per signal only if it beats the baseline)
    ml_report = None
    if cfg.ml.enabled:
        from backend.ml.model import signal_frame, train_and_score

        sec_of = {r["s"]: r.get("sec") for r in rows}
        today = signal_frame(signals, rows_by, reg["above"], sec_of)
        try:
            ml_report, probs = train_and_score(cfg, reports, prepared, by_key, today)
        except Exception:  # never let the optional model break the daily scan
            log.exception("ml: training failed")
            ml_report, probs = None, None
        if ml_report is not None and probs is not None:
            for d, pr in zip(signals, probs, strict=True):
                d["ml_prob"] = round(float(pr) * 100, 1) if ml_report["useful"] else None
    session = latest_session(data_by_sym)
    as_of = str(session.date()) if session is not None else reg["date"]

    # ---- picks: score, look up earnings for the leaders, re-score
    prelim = top_picks(signals, rows_by, sectors_by, reg["above"], n=25)
    ev: dict[str, dict] = {}
    if events:
        from backend.data.events import fetch_events

        ev = fetch_events([p["symbol"] for p in prelim], dt.date.fromisoformat(as_of))
    earn = {s: e.get("earnings_in_days") for s, e in ev.items()}
    picks = top_picks(signals, rows_by, sectors_by, reg["above"], earn, n=10)
    for p in picks:
        p["events"] = ev.get(p["symbol"], {"earnings_date": None, "earnings_in_days": None,
                                           "news": []})

    ai = None
    if llm and commentary.available(cfg) and picks:
        extra = {p["symbol"]: {"earnings_date": p["events"].get("earnings_date"),
                               "earnings_in_days": p["events"].get("earnings_in_days"),
                               "news_headlines": p["events"].get("news")} for p in picks}
        ai = commentary.generate(cfg, commentary.build_input(picks, reg, extra), out, as_of)

    # ---- futures strategies: separate data, test and account, so they join in only here,
    # after the scores and picks that compare share strategies with each other
    fut = confirm_rep = None
    if cfg.fno.enabled:
        try:
            fut = build_section(store, cfg, force=(backtest == "force"))
            if fut.watch:  # the same dicts are in the top picks
                tag_signals(signals, fut.status["date"], fut.watch["stocks"])
            signals += fut.signals
            confirm_rep = confirm.run(store, cfg, force=(backtest == "force"))
        except Exception:  # must never break the share scan
            log.exception("futures section failed")

    # ---- write
    counts: dict[str, int] = {}
    for s in signals:
        counts[s["strategy"]] = counts.get(s["strategy"], 0) + 1
    strat_cards = []
    ranked = sorted([reports[k] for k in by_key if k in reports], key=rank_key)
    rank_of = {rep["strategy"]: i + 1 for i, rep in enumerate(ranked)}
    for s in strategies:
        rep = reports.get(s.key) or {}
        strat_cards.append({
            **{k: v for k, v in s.info().items() if k in INFO_KEYS},
            "signals_today": counts.get(s.key, 0), "rank": rank_of.get(s.key),
            "backtest": summaries.get(s.key),
            "equity_curve": (rep.get("full") or {}).get("equity_curve", []),
            "monte_carlo": mc_brief(rep.get("monte_carlo")),
        })
    if fut:
        strat_cards += fut.cards
    for k, rep in {**reports, **(fut.reports if fut else {})}.items():
        write_json(out / "backtests" / f"{k}.json", rep)

    write_json(out / "summary.json", {
        "built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "as_of": as_of, "universe": universe, "regime": reg,
        "breadth_all": round(100 * sum((x["d200"] or 0) > 0 for x in rows) / max(1, len(rows))),
        "sectors": sectors, "signal_counts": counts, "n_signals": len(signals),
        "coverage": {**coverage(store, cfg, len(rows), universe), "last": reg["date"]},
        "anomalies": anomalies(store), "sizing": cfg.sizing.model_dump(),
        "filters": cfg.filters.model_dump(), "backtest_config": cfg.backtest.model_dump(),
        "ai_available": ai is not None,
        "ml": None if not ml_report else {"useful": ml_report["useful"],
                                          "skill_pct": ml_report.get("skill_pct")},
        "nifty_chart": chart_payload(bench_df, 500, cfg),
    })
    write_json(out / "strategies.json", {"strategies": strat_cards})
    write_json(out / "signals.json", {"date": as_of, "signals": signals,
                                       "fno": fut.status if fut else None})
    if fut and fut.watch:
        write_json(out / "fno.json", {**fut.status, **fut.watch, "tags": cfg.fno.tags.model_dump(),
                                      "built": dt.datetime.now(dt.UTC).isoformat("T", "minutes")})
    if confirm_rep:
        write_json(out / "confirm.json", confirm_rep)
    write_json(out / "ml.json", {"enabled": cfg.ml.enabled, "report": ml_report})
    write_json(out / "stocks.json", {"date": reg["date"], "rows": rows})
    write_json(out / "picks.json", {
        "date": as_of, "picks": picks, "commentary": ai,
        "method": picks_module.__doc__,
    })

    # ---- per-stock detail files
    with_signal = {s["ticker"] for s in signals}
    want = set(data_by_sym) if stock_files == "all" else with_signal | {
        p["symbol"] for p in picks}
    stock_dir = out / "stock"
    if stock_dir.exists():
        shutil.rmtree(stock_dir)
    trades_by_sym: dict[str, list] = {}
    for k, t in prepared.items():
        if t is None or t.empty:
            continue
        sub = t[t["symbol"].isin(want)]
        for row in sub.itertuples(index=False):
            trades_by_sym.setdefault(row.symbol, []).append({
                "strategy": k, "name": by_key[k].name, "signal_date": row.signal_date,
                "entry_date": row.entry_date, "exit_date": row.exit_date,
                "entry": r(row.entry), "exit": r(row.exit), "ret_pct": r(row.ret_pct),
                "r": r(row.r), "exit_reason": row.exit_reason, "win": bool(row.win),
            })
    for sym, past in (past_trades(fut, want) if fut else {}).items():
        trades_by_sym.setdefault(sym, []).extend(past)
    sig_by_sym: dict[str, list] = {}
    for s in signals:
        sig_by_sym.setdefault(s["ticker"], []).append(s)
    for sym in want:
        df = data_by_sym.get(sym)
        if df is None:  # an F&O stock outside the chosen index
            df = store.load(sym)
        if df.empty:
            continue
        past = sorted(trades_by_sym.get(sym, []), key=lambda z: z["signal_date"], reverse=True)
        write_json(stock_dir / f"{sym}.json", {
            "symbol": sym, "row": rows_by.get(sym), "chart": chart_payload(df, 300, cfg),
            "signals": sig_by_sym.get(sym, []), "past_trades": past[:60],
            "past_summary": _past_summary(past),
        })
    if cfg.fno.enabled:
        from backend.data.coverage import build_coverage

        write_json(out / "coverage.json", build_coverage(store, cfg))
    day = None
    if intraday:
        try:
            from backend import intraday as intra

            mode = intra.auto_mode() if intraday == "auto" else intraday
            out = intra.run(mode, cfg)
            day = {"mode": mode, "watchlist": len(out["watchlist"]),
                   "best": len((out["live"] or {}).get("best", []))}
        except Exception:  # the day-trading section must never break the swing scan
            log.exception("intraday section failed")
    log.info("pipeline done in %.0fs: %d signals, %d picks", time.time() - t0, len(signals),
             len(picks))
    return {"as_of": as_of, "signals": len(signals), "picks": len(picks), "ai": ai is not None,
            "intraday": day}


def _past_summary(past: list[dict]) -> dict:
    if not past:
        return {"trades": 0}
    df = pd.DataFrame(past)
    return {"trades": len(df), "win_rate": r(df["win"].mean() * 100, 1),
            "avg_r": r(df["r"].mean()), "by_strategy": df.groupby("name").size().to_dict()}


def main(argv: list[str] | None = None) -> int:
    from backend.core.db import get_engine
    from backend.core.logging import setup_logging

    ap = argparse.ArgumentParser(prog="backend.pipeline")
    ap.add_argument("--no-update", action="store_true", help="skip the price download")
    ap.add_argument("--backtest", choices=["auto", "force", "skip"], default="auto")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--no-events", action="store_true", help="skip earnings/news lookups")
    ap.add_argument("--stock-files", choices=["signals", "all"], default="signals")
    ap.add_argument("--intraday", choices=["auto", "plan", "morning", "off"], default="auto",
                    help="day-trading section: auto = morning update during market hours (IST)")
    args = ap.parse_args(argv)
    setup_logging()
    res = run_daily(get_config(), PriceStore(get_engine()), update=not args.no_update,
                    backtest=args.backtest, llm=not args.no_llm, stock_files=args.stock_files,
                    events=not args.no_events,
                    intraday=None if args.intraday == "off" else args.intraday)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
