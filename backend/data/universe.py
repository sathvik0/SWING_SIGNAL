"""Universe CSVs (Nifty 50/100/200/500 + custom watchlist) and sector mapping.

NSE's constituent files have the columns:
    Company Name, Industry, Symbol, Series, ISIN Code
`Industry` is used as the sector. A custom watchlist may use the same layout or just
a `Symbol` column (sector is then looked up from the other universe files).
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from pathlib import Path

import requests

from backend.data.store import PriceStore

log = logging.getLogger(__name__)

NSE_INDEX_FILES = {
    "nifty50": "ind_nifty50list.csv",
    "nifty100": "ind_nifty100list.csv",
    "nifty200": "ind_nifty200list.csv",
    "nifty500": "ind_nifty500list.csv",
}
EXPECTED_SIZE = {"nifty50": 50, "nifty100": 100, "nifty200": 200, "nifty500": 500}
NSE_BASE_URLS = [
    "https://nsearchives.nseindia.com/content/indices/",
    "https://archives.nseindia.com/content/indices/",
]
WATCHLIST = "watchlist"


@dataclass(frozen=True)
class Member:
    symbol: str
    name: str | None = None
    industry: str | None = None
    isin: str | None = None


def parse_universe_csv(text: str) -> list[Member]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if reader.fieldnames is None:
        return []
    cols = {c.strip().lower(): c for c in reader.fieldnames}
    sym_col = cols.get("symbol") or cols.get("ticker")
    if sym_col is None:
        raise ValueError("universe CSV needs a 'Symbol' column")
    members: list[Member] = []
    seen: set[str] = set()
    for row in reader:
        sym = (row.get(sym_col) or "").strip().upper().removesuffix(".NS")
        if not sym or sym in seen:
            continue
        series = (row.get(cols.get("series", ""), "") or "").strip()
        if series and series not in {"EQ", "BE", "BZ", "RR", "IV"}:  # equities, REITs, InvITs
            continue
        seen.add(sym)
        members.append(
            Member(
                symbol=sym,
                name=(row.get(cols.get("company name", ""), "") or "").strip() or None,
                industry=(row.get(cols.get("industry", ""), "") or "").strip() or None,
                isin=(row.get(cols.get("isin code", ""), "") or "").strip() or None,
            )
        )
    return members


def universe_path(universes_dir: Path, name: str) -> Path:
    return Path(universes_dir) / f"{name}.csv"


def load_universe(universes_dir: Path, name: str) -> list[Member]:
    path = universe_path(universes_dir, name)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Run `python -m backend.data.cli refresh-universes` "
            f"or create it with a 'Symbol' column."
        )
    return parse_universe_csv(path.read_text(encoding="utf-8"))


def available_universes(universes_dir: Path) -> list[str]:
    return sorted(p.stem for p in Path(universes_dir).glob("*.csv"))


def download_universe(name: str, timeout: float = 20.0) -> str:
    """Fetch an NSE index constituent CSV. Raises on failure or a malformed file."""
    fname = NSE_INDEX_FILES[name]
    last: Exception | None = None
    for base in NSE_BASE_URLS:
        try:
            r = requests.get(
                base + fname,
                headers={"User-Agent": "Mozilla/5.0 (swing-scanner)"},
                timeout=timeout,
            )
            r.raise_for_status()
            members = parse_universe_csv(r.text)
            if len(members) < 0.9 * EXPECTED_SIZE[name]:
                raise ValueError(f"only {len(members)} rows in {fname}")
            return r.text
        except Exception as exc:  # try the mirror
            last = exc
            log.warning("universe download from %s failed: %s", base, exc)
    raise RuntimeError(f"could not download {name}: {last}")


def refresh_universe_files(universes_dir: Path, names: list[str] | None = None) -> dict[str, int]:
    """Download NSE constituent files. A failed download keeps the existing file."""
    universes_dir = Path(universes_dir)
    universes_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for name in names or list(NSE_INDEX_FILES):
        try:
            text = download_universe(name)
        except Exception as exc:
            log.error("keeping existing %s file: %s", name, exc)
            continue
        universe_path(universes_dir, name).write_text(text, encoding="utf-8")
        counts[name] = len(parse_universe_csv(text))
        log.info("refreshed %s: %d symbols", name, counts[name])
    return counts


def sync_universes_to_db(store: PriceStore, universes_dir: Path) -> int:
    """Upsert every symbol found in the universe files with its name, sector and memberships."""
    meta: dict[str, Member] = {}
    membership: dict[str, set[str]] = {}
    for name in available_universes(universes_dir):
        for m in load_universe(universes_dir, name):
            membership.setdefault(m.symbol, set()).add(name)
            prev = meta.get(m.symbol)
            # keep the richest record (watchlist files may only have the symbol)
            if prev is None or (m.industry and not prev.industry):
                meta[m.symbol] = m
    records = []
    for sym, m in meta.items():
        rec = {"symbol": sym, "kind": "equity", "universes": ",".join(sorted(membership[sym]))}
        if m.name:
            rec["name"] = m.name
        if m.industry:
            rec["industry"] = m.industry
        if m.isin:
            rec["isin"] = m.isin
        records.append(rec)
    # stocks dropped from every universe file (index rebalance) lose their memberships;
    # their price history is kept
    store.clear_universes_except(list(meta))
    return store.upsert_symbols(records)
