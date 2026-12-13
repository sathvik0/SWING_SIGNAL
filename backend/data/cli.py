"""Data-layer command line.

    python -m backend.data.cli init-db
    python -m backend.data.cli refresh-universes
    python -m backend.data.cli update [--universe nifty500] [--symbols RELIANCE,TCS]
    python -m backend.data.cli status
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from backend.core.config import get_config
from backend.core.db import get_engine, upgrade_db
from backend.core.logging import setup_logging
from backend.core.models import UpdateRun
from backend.data.providers import make_provider
from backend.data.store import PriceStore
from backend.data.universe import (
    WATCHLIST,
    load_universe,
    refresh_universe_files,
    sync_universes_to_db,
)
from backend.data.updater import DataUpdater


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backend.data.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="create/upgrade database tables")
    sub.add_parser("refresh-universes", help="download NSE constituent CSVs + sector map")
    up = sub.add_parser("update", help="download/refresh daily OHLCV")
    up.add_argument("--universe", help="nifty50|nifty100|nifty200|nifty500|watchlist")
    up.add_argument("--symbols", help="comma-separated NSE symbols (overrides --universe)")
    sub.add_parser("status", help="show database coverage and the last update run")
    args = parser.parse_args(argv)

    setup_logging()
    cfg = get_config()
    engine = get_engine()
    upgrade_db(engine)
    store = PriceStore(engine)
    udir = cfg.path(cfg.data.universes_dir)

    if args.cmd == "init-db":
        print("database ready")
    elif args.cmd == "refresh-universes":
        counts = refresh_universe_files(udir)
        n = sync_universes_to_db(store, udir)
        print(f"downloaded: {counts}; {n} symbols synced to DB")
    elif args.cmd == "update":
        sync_universes_to_db(store, udir)
        if args.symbols:
            symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
            universe = "custom"
        else:
            universe = args.universe or cfg.data.universe
            symbols = [m.symbol for m in load_universe(udir, universe)]
        report = DataUpdater(make_provider(cfg), store, cfg.data).update(symbols, universe)
        print(report.summary())
        for sym, err in sorted(report.failed.items()):
            print(f"  FAILED {sym}: {err}")
        return 1 if report.failed and len(report.failed) == report.total else 0
    elif args.cmd == "status":
        info = store.symbol_info()
        print(f"symbols: {len(info)} ({int(info['active'].sum()) if len(info) else 0} active)")
        if len(info):
            dates = info.dropna(subset=["last_date"])
            print(f"latest bar: {dates['last_date'].max()}  earliest: {dates['first_date'].min()}")
            if len(dates) < len(info):
                print(f"no data: {sorted(set(info.index) - set(dates.index))}")
            an = store.load_anomalies()
            if len(an):
                print("anomalies:", an.groupby("kind").size().to_dict())
            print("by universe:", {
                u: int(info["universes"].str.split(",").apply(lambda x, u=u: u in x).sum())
                for u in ["nifty50", "nifty100", "nifty200", "nifty500", WATCHLIST]
            })
        with engine.connect() as conn:
            run = conn.execute(select(UpdateRun).order_by(UpdateRun.id.desc()).limit(1)).first()
        if run:
            print(
                f"last update: {run.finished_at} universe={run.universe} "
                f"updated={run.symbols_updated} resynced={run.symbols_resynced} "
                f"failed={run.symbols_failed}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
