"""F&O, delivery and corporate-action data from NSE's daily files.

    python -m backend.data.fno_cli update [--budget-min 30] [--from 2024-01-01] [--to ...]
    python -m backend.data.fno_cli import FILE_OR_FOLDER   # files downloaded by hand
    python -m backend.data.fno_cli status
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from backend.core.config import get_config
from backend.core.db import get_engine, upgrade_db
from backend.core.logging import setup_logging
from backend.data.coverage import build_coverage
from backend.data.fno_updater import FnoUpdater
from backend.data.store import PriceStore
from backend.data.universe import sync_universes_to_db


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="backend.data.fno_cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update", help="download what is missing, newest day first")
    up.add_argument("--from", dest="start", type=dt.date.fromisoformat)
    up.add_argument("--to", dest="end", type=dt.date.fromisoformat)
    up.add_argument("--budget-min", type=float, help="stop after this many minutes; the next "
                                                     "run carries on from there")
    up.add_argument("--refetch", action="store_true", help="download again even if stored")
    im = sub.add_parser("import", help="load NSE files downloaded by hand (original names)")
    im.add_argument("path", type=Path)
    sub.add_parser("status", help="what is loaded and what is missing")
    args = ap.parse_args(argv)

    setup_logging()
    cfg = get_config()
    engine = get_engine()
    upgrade_db(engine)
    store = PriceStore(engine)
    if args.cmd == "status":
        print_status(build_coverage(store, cfg))
        return 0
    # the index lists decide which stocks' delivery data is kept
    sync_universes_to_db(store, cfg.path(cfg.data.universes_dir))
    up_ = FnoUpdater(store, cfg)
    if args.cmd == "update":
        rep = up_.update(args.start, args.end, args.budget_min, args.refetch)
    else:
        if not args.path.exists():
            print(f"{args.path} not found")
            return 2
        rep = up_.import_path(args.path)
    sync_universes_to_db(store, cfg.path(cfg.data.universes_dir))
    print(rep.summary())
    for p in rep.problems[:20]:
        print("  !", p)
    if len(rep.problems) > 20:
        print(f"  ... and {len(rep.problems) - 20} more (see status)")
    return 1 if rep.problems and not rep.counts["ok"] else 0


def print_status(c: dict) -> None:
    print(f"target: {c['from']} to {c['to']}; F&O stocks on {c['fno']['date']}: "
          f"{c['fno']['count']}")
    for s in c["sources"]:
        print(f"  {s['label']:<50} {s['ok']:>5} days  {s['first']} to {s['last']}  "
              f"gaps {s['gaps']}  not downloaded {s['not_loaded']}")
    for g in c["gaps"][:15]:
        print(f"    gap {g['date']} {g['source']}: {g['status']} {g['detail'] or ''}")


if __name__ == "__main__":
    sys.exit(main())
