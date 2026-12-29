"""Reports for the futures strategies: every holding profile and direction, split by time.

    python -m backend.backtest.fno_report [--strategy KEY] [--force]

Time split (fixed dates in config.yaml, so they never drift):
  tuning      start .. tune_end            settings may be compared here
  validation  .. validation_end            checks a choice made on tuning
  final test  everything later             LOCKED: the data is cut off before it is read

Results are saved to data/fno_backtest/ and committed. They only change when the rules, the
sizing or the charges change, and GitHub's machine does not always hold the ten years of
files needed to work them out again. Every set of settings ever run is added to
settings_log.json: the more that were tried, the less a good result means.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.backtest.futures import CHARGES_FILE, portfolio, run_profile
from backend.core.config import AppConfig, FuturesConfig, get_config
from backend.data.fno_frame import FnoStock, allowed, load_stocks
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore
from backend.strategies.fno_base import DEFAULT_HOLD, FnoStrategy
from backend.strategies.registry import load_strategies

log = logging.getLogger(__name__)
VERSION = 1
MIN_TRADES = 100  # fewer = "insufficient evidence"
FORWARD_DAYS = (5, 10, 20, 30)
SIDES = {"all": None, "long": 1, "short": -1}


def report_dir(cfg: AppConfig) -> Path:
    d = cfg.path("data/fno_backtest")
    d.mkdir(parents=True, exist_ok=True)
    return d


def futures_strategies(cfg: AppConfig) -> list[FnoStrategy]:
    out = load_strategies(cfg.strategies, "futures")
    for s in out:
        s.futures = cfg.fno.futures
    return out


# ------------------------------------------------------------------ statistics
def r2(v, nd: int = 2):
    return None if v is None or not np.isfinite(v) else round(float(v), nd)


def mean_ci(t: pd.DataFrame, col: str = "r", runs: int = 2000) -> list[float] | None:
    """95% range for the average. Whole months are resampled, because trades of the same
    weeks rise and fall together and are not independent evidence."""
    months = pd.to_datetime(t["signal_date"]).dt.to_period("M")
    g = t.groupby(months)[col].agg(["sum", "count"]).to_numpy(dtype=float)
    if len(g) < 6:
        return None
    pick = np.random.default_rng(7).integers(0, len(g), (runs, len(g)))
    tot = g[pick].sum(axis=1)
    lo, hi = np.percentile(tot[:, 0] / tot[:, 1], [2.5, 97.5])
    return [r2(lo), r2(hi)]


def stats(t: pd.DataFrame, years: float | None = None, full: bool = True) -> dict[str, Any]:
    n = len(t)
    if n == 0:
        return {"trades": 0, "enough": False}
    w, lose = t[t["net"] > 0], t[t["net"] <= 0]
    gain, loss = w["r"].sum(), -lose["r"].sum()
    out = {
        "trades": n, "enough": n >= MIN_TRADES, "win_rate": r2(len(w) / n * 100, 1),
        "expectancy_r": r2(t["r"].mean(), 3), "profit_factor": r2(gain / loss) if loss else None,
        "avg_hold_days": r2(t["hold_days"].mean(), 1),
    }
    if not full:
        return out
    return {
        **out, "ci": mean_ci(t), "trades_per_year": r2(n / years, 1) if years else None,
        "avg_win_r": r2(w["r"].mean()), "avg_loss_r": r2(lose["r"].mean()),
        "avg_win_pct": r2(w["ret_pct"].mean()), "avg_loss_pct": r2(lose["ret_pct"].mean()),
        "largest_loss_r": r2(t["r"].min()), "expectancy_pct": r2(t["ret_pct"].mean()),
        "gross_r": r2(t["gross_r"].mean(), 3), "today_r": r2(t["r_today"].mean(), 3),
        "target_rate": r2(t["hit_t1"].mean() * 100, 1),
        "mfe_r": r2(t["mfe"].mean()), "mae_r": r2(t["mae"].mean()),
        "best_move_r": r2(t["mfe"].max()), "worst_move_r": r2(t["mae"].min()),
        "rolled": r2((t["rolls"] > 0).mean() * 100, 1),
        "exits": {str(k): int(v) for k, v in t["exit_reason"].value_counts().items()},
    }


def forward_returns(stocks: dict[str, FnoStock], sig: dict[str, pd.Series]) -> pd.DataFrame:
    """Share price change from the next open to the close N sessions later, in the signal's
    direction, before costs. Counts every signal, traded or not."""
    rows = []
    for sym, s in stocks.items():
        g = sig[sym].to_numpy()
        o, c, idx = s.f["open"].to_numpy(), s.f["close"].to_numpy(), s.f.index
        for i in np.flatnonzero(g):
            row = {"signal_date": idx[i], "side": int(g[i])}
            for n in FORWARD_DAYS:
                j = i + n
                ok = j < len(c) and not any(idx[i] < e <= idx[j] for e in s.events)
                row[n] = (c[j] / o[i + 1] - 1) * 100 * g[i] if ok else np.nan
            rows.append(row)
    return pd.DataFrame(rows, columns=["signal_date", "side", *FORWARD_DAYS])


# ------------------------------------------------------------------ signals
def filtered_signals(strat: FnoStrategy, s: FnoStock, c: FuturesConfig,
                     nifty: pd.Series) -> pd.Series:
    """The strategy's signals after the filters. Days whose lookback contains a demerger or
    rights issue are dropped: the price series has a step there."""
    f = s.f
    g = strat.signals(f).where(allowed(f, c), 0)
    for e in s.events:
        k = f.index.searchsorted(e)
        g.iloc[k: k + strat.lookback_bars] = 0
    if c.nifty_dma and len(nifty):
        up = nifty > nifty.rolling(c.nifty_dma, min_periods=c.nifty_dma).mean()
        side = up.astype(int).mul(2).sub(1).reindex(f.index, method="ffill").fillna(0)
        g = g.where(np.sign(g) == side, 0)
    return g.astype(int)


# ------------------------------------------------------------------ report
def market_regime(nifty: pd.Series) -> pd.Series:
    """"bull" / "bear" = Nifty above / below its 200-day average, "unknown" before 200 days."""
    sma = nifty.rolling(200).mean()
    return pd.Series(np.where(sma.isna(), "unknown", np.where(nifty > sma, "bull", "bear")),
                     index=nifty.index)


def build(strat: FnoStrategy, cfg: AppConfig, stocks: dict[str, FnoStock], cal: np.ndarray,
          nifty: pd.Series) -> tuple[dict[str, Any], pd.DataFrame]:
    """(report, trades of the default profile). `stocks` must already be cut at
    validation_end; this is checked, not assumed."""
    c = cfg.fno.futures
    start, mid, end = (pd.Timestamp(x) for x in (c.start, c.tune_end, c.validation_end))
    if any(s.f.index[-1] > end for s in stocks.values()):
        raise ValueError("data after validation_end was loaded: the final test is locked")
    t0, cap = time.time(), cfg.fno.backtest_capital
    regime = market_regime(nifty)
    sig = {k: filtered_signals(strat, s, c, nifty) for k, s in stocks.items()}
    sig = {k: g.where(g.index >= start, 0) for k, g in sig.items()}
    periods = {"tuning": (start, mid), "validation": (mid + pd.Timedelta(days=1), end),
               "both": (start, end)}
    days = pd.DatetimeIndex(cal)
    stock_days = {k: s.f.index for k, s in stocks.items()}

    def within(t: pd.DataFrame, p: str) -> pd.DataFrame:
        a, b = periods[p]
        return t[(t["signal_date"] >= a) & (t["signal_date"] <= b)] if len(t) else t

    profiles, keep = {}, pd.DataFrame()
    for key, h in c.holding.items():
        trades, marks, skipped = run_profile(stocks, sig, h, c, cap, cal, regime)
        sides = {}
        for name, sd in SIDES.items():
            t = trades if sd is None or trades.empty else trades[trades["side"] == sd]
            sides[name] = {p: stats(within(t, p), (b - a).days / 365.25)
                           for p, (a, b) in periods.items()}
            if len(t):
                sides[name]["by_year"] = {str(y): stats(g, full=False) for y, g in t.groupby(
                    t["signal_date"].dt.year)}
                sides[name]["by_regime"] = {str(k): stats(g, full=False)
                                            for k, g in t.groupby("regime")}
            pf = {p: portfolio(within(t, p), marks, days[(days >= a) & (days <= b)],
                               stock_days, c, cap) for p, (a, b) in periods.items()}
            for p in ("tuning", "validation"):
                pf[p].pop("equity_curve")
            sides[name]["portfolio"] = pf
        profiles[key] = {
            **h.model_dump(), "sides": sides,
            "skipped": {str(k): int(v) for k, v in skipped["reason"].value_counts().items()},
        }
        if key == DEFAULT_HOLD:
            keep = trades
    fwd = forward_returns(stocks, sig)
    forward = {}
    for name, sd in SIDES.items():
        t = fwd if sd is None else fwd[fwd["side"] == sd]
        forward[name] = {p: {"signals": len(x := within(t, p)), **{
            str(n): {"avg_pct": r2(x[n].mean()), "up_pct": r2((x[n].dropna() > 0).mean() * 100, 1)}
            for n in FORWARD_DAYS}} for p in periods}
    if len(keep):  # what the hit rate of a new signal is matched on
        keep["features"] = [_features(stocks[t.symbol].f, t.signal_date, t.regime)
                            for t in keep.itertuples()]
    return {
        "kind": "futures", "strategy": strat.key, "name": strat.name, "number": strat.number,
        "params": strat.params, "settings": c.model_dump(mode="json"), "capital": cap,
        "start": c.start.isoformat(), "tune_end": c.tune_end.isoformat(),
        "validation_end": c.validation_end.isoformat(), "min_trades": MIN_TRADES,
        "default_hold": DEFAULT_HOLD, "stocks": sum(bool(g.any()) for g in sig.values()),
        "universe_size": len(stocks), "signals": int(sum((g != 0).sum() for g in sig.values())),
        "profiles": profiles, "forward": forward,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "runtime_s": r2(time.time() - t0, 1),
    }, keep


def _features(f: pd.DataFrame, day: pd.Timestamp, regime: str) -> dict:
    x = f.loc[day]
    return {"rsi14": r2(x.rsi14, 1), "atr_pct": r2(x.atr14 / x.close * 100),
            "volume_ratio": r2(x.vol_ratio), "dist_200dma_pct": r2((x.close / x.sma200 - 1) * 100),
            "market_regime": regime}


# ------------------------------------------------------------------ cache + settings log
def settings_key(strat: FnoStrategy, cfg: AppConfig) -> str:
    # 10 and 10.0 are the same setting
    params = {k: float(v) if type(v) is int else v for k, v in strat.params.items()}
    blob = json.dumps({
        "v": VERSION, "s": strat.key, "p": params, "cap": cfg.fno.backtest_capital,
        "f": cfg.fno.futures.model_dump(mode="json"), "c": CHARGES_FILE.read_text("utf-8"),
    }, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def settings_log(cfg: AppConfig) -> list[dict]:
    p = report_dir(cfg) / "settings_log.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def tried(cfg: AppConfig, strategy: str) -> int:
    return sum(x["strategy"] == strategy for x in settings_log(cfg))


def log_settings(strat: FnoStrategy, cfg: AppConfig, rep: dict) -> None:
    """Record this set of settings and what it scored, once."""
    rows, key = settings_log(cfg), settings_key(strat, cfg)
    if any(x["key"] == key for x in rows):
        return
    c = cfg.fno.futures
    rows.append({
        "key": key, "strategy": strat.key, "first_run": dt.date.today().isoformat(),
        "params": strat.params,
        "settings": c.model_dump(mode="json", exclude={"holding"}),
        "holding": list(c.holding), "tuning": {
            k: {"trades": (s := p["sides"]["all"]["tuning"])["trades"],
                "expectancy_r": s.get("expectancy_r")} for k, p in rep["profiles"].items()},
    })
    (report_dir(cfg) / "settings_log.json").write_text(
        json.dumps(rows, indent=1, default=str) + "\n", encoding="utf-8")


def load_report(cfg: AppConfig, key: str) -> dict | None:
    p = report_dir(cfg) / f"{key}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def load_trades(cfg: AppConfig, key: str) -> pd.DataFrame:
    p = report_dir(cfg) / f"{key}_trades.csv.gz"
    if not p.exists():
        return pd.DataFrame()
    t = pd.read_csv(p)
    t["features"] = t["features"].map(json.loads)
    return t


def save(cfg: AppConfig, rep: dict, trades: pd.DataFrame, key: str) -> dict:
    d = report_dir(cfg)
    rep = {**rep, "cache_key": key}
    (d / f"{rep['strategy']}.json").write_text(json.dumps(rep, separators=(",", ":"),
                                                          default=str), encoding="utf-8")
    t = trades.copy()
    if len(t):
        t["features"] = t["features"].map(json.dumps)
        for c in ("signal_date", "entry_date", "exit_date"):
            t[c] = pd.to_datetime(t[c]).dt.date
        t = t.sort_values(["signal_date", "symbol"]).round(4)
    # mtime fixed, so the same trades always give the same file
    t.to_csv(d / f"{rep['strategy']}_trades.csv.gz", index=False,
             compression={"method": "gzip", "mtime": 1})
    return rep


def history_complete(fs: FnoStore, c: FuturesConfig) -> bool:
    """Are the futures files for the whole tested period loaded (at most 1% missing)?"""
    days = fs.sessions()
    have = ((days >= pd.Timestamp(c.start)) & (days <= pd.Timestamp(c.validation_end))).sum()
    return have >= 0.99 * 247 * (c.validation_end - c.start).days / 365.25


def test_data(store: PriceStore, cfg: AppConfig):
    """(stocks, calendar, Nifty closes), all cut at validation_end. The calendar itself runs
    on: trading days are public in advance and carry no prices."""
    end = pd.Timestamp(cfg.fno.futures.validation_end)
    stocks = load_stocks(store.engine, cfg, end=end)
    nifty = store.load(cfg.data.index_symbol, end=end.date())["close"]
    return stocks, FnoStore(store.engine).sessions().to_numpy(), nifty


def run_all(store: PriceStore, cfg: AppConfig, strats: list[FnoStrategy],
            force: bool = False) -> dict[str, dict]:
    """Saved reports, worked out again where the rules changed and the history is there.
    Without the history the last report is kept and marked `outdated`."""
    out, todo = {}, []
    for s in strats:
        rep, key = load_report(cfg, s.key), settings_key(s, cfg)
        if rep and rep.get("cache_key") == key and not force:
            out[s.key] = rep
        else:
            todo.append((s, key, rep))
    if todo and not history_complete(FnoStore(store.engine), cfg.fno.futures):
        for s, key, rep in todo:
            log.warning("%s: futures history is incomplete, not tested", s.key)
            if rep:
                out[s.key] = {**rep, "outdated": rep.get("cache_key") != key}
        todo = []
    if todo:
        data = test_data(store, cfg)
        for s, key, _ in todo:
            rep, trades = build(s, cfg, *data)
            out[s.key] = save(cfg, rep, trades, key)
            log_settings(s, cfg, rep)
            log.info("futures backtest %s: %d signals, %.0fs", s.key, rep["signals"],
                     rep["runtime_s"])
    return {k: {**v, "settings_tried": tried(cfg, k)} for k, v in out.items()}


def main(argv: list[str] | None = None) -> int:
    from backend.core.db import get_engine
    from backend.core.logging import setup_logging

    ap = argparse.ArgumentParser(prog="backend.backtest.fno_report")
    ap.add_argument("--strategy", action="append")
    ap.add_argument("--force", action="store_true", help="ignore saved reports")
    args = ap.parse_args(argv)
    setup_logging()
    cfg = get_config()
    strats = [s for s in futures_strategies(cfg) if not args.strategy or s.key in args.strategy]
    for rep in run_all(PriceStore(get_engine()), cfg, strats, args.force).values():
        print(f"\n{rep['name']}: {rep['signals']} signals, {rep['settings_tried']} setting(s) "
              f"tried. Final test after {rep['validation_end']} is locked.")
        print(f"{'holding':26} {'side':6} {'period':11} {'trades':>6} {'win%':>5} {'R':>7} "
              f"{'95% range':>15} {'PF':>5} {'gross R':>8} {'today R':>8} {'CAGR':>6} {'maxDD':>6}")
        for p in rep["profiles"].values():
            for side in SIDES:
                for per in ("tuning", "validation"):
                    s, f = p["sides"][side][per], p["sides"][side]["portfolio"][per]
                    if not s["trades"]:
                        continue
                    ci = "{:+.2f}..{:+.2f}".format(*s["ci"]) if s["ci"] else "-"
                    print(f"{p['name']:26} {side:6} {per:11} {s['trades']:>6} "
                          f"{s['win_rate']:>5.1f} {s['expectancy_r']:>+7.3f} {ci:>15} "
                          f"{s['profit_factor'] or 0:>5.2f} {s['gross_r']:>+8.3f} "
                          f"{s['today_r']:>+8.3f} {f['cagr_pct'] or 0:>6.1f} "
                          f"{f['max_drawdown_pct'] or 0:>6.1f}"
                          f"{'' if s['enough'] else '  insufficient evidence'}")
            print(f"{'':26} skipped: {p['skipped']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
