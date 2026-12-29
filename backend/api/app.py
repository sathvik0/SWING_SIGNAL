"""FastAPI backend.

Read endpoints serve the latest daily snapshot (data/snapshot, written by
backend.pipeline). Write endpoints run scans and backtests in a background job.

    uvicorn backend.api.app:app --reload
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.core.config import ROOT_DIR, get_config
from backend.core.db import get_engine
from backend.data.fno_store import FnoStore
from backend.data.store import PriceStore

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ jobs
class Jobs:
    """Tiny in-process job runner: one heavy job at a time (scan or backtest)."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def running(self) -> dict | None:
        return next((j for j in self.jobs.values() if j["status"] == "running"), None)

    def start(self, kind: str, fn, **meta) -> dict:
        with self.lock:
            if (cur := self.running()) is not None:
                raise HTTPException(409, f"a {cur['kind']} job is already running")
            job = {"id": uuid.uuid4().hex[:10], "kind": kind, "status": "running",
                   "started": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                   "result": None, "error": None, **meta}
            self.jobs[job["id"]] = job

        def run() -> None:
            try:
                job["result"] = fn()
                job["status"] = "done"
            except Exception as e:  # surfaced to the UI
                log.exception("%s job failed", kind)
                job["status"], job["error"] = "error", str(e)
            job["finished"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")

        threading.Thread(target=run, daemon=True).start()
        return job


JOBS = Jobs()


def snapshot_path(name: str) -> Path:
    return get_config().path("data/snapshot") / name


def read_snapshot(name: str) -> Any:
    p = snapshot_path(name)
    if not p.exists():
        raise HTTPException(404, f"{name} not built yet: run a scan first")
    return json.loads(p.read_text(encoding="utf-8"))


def run_pipeline(update: bool = True, backtest: str = "auto", fno_minutes: float = 3) -> dict:
    from backend.pipeline import run_daily

    if update and get_config().fno.enabled:
        from backend.data.fno_updater import refresh_quietly

        refresh_quietly(get_config(), PriceStore(get_engine()), budget_min=fno_minutes)
    return run_daily(get_config(), PriceStore(get_engine()), update=update, backtest=backtest)


# ------------------------------------------------------------------ settings
SETTINGS_FILE = "data/settings.json"


class Settings(BaseModel):
    capital: float = Field(1_000_000, gt=0)
    risk_pct: float = Field(1.0, gt=0, le=10)
    max_position_pct: float = Field(20.0, gt=0, le=100)
    min_price: float = Field(50.0, ge=0)
    min_avg_turnover_cr: float = Field(5.0, ge=0)
    market_filter: bool = False
    universe: str = "nifty500"


def load_settings() -> Settings:
    cfg = get_config()
    p = cfg.path(SETTINGS_FILE)
    base = Settings(capital=cfg.sizing.capital, risk_pct=cfg.sizing.risk_pct,
                    max_position_pct=cfg.sizing.max_position_pct,
                    min_price=cfg.filters.min_price,
                    min_avg_turnover_cr=cfg.filters.min_avg_turnover_cr,
                    market_filter=cfg.filters.market_filter, universe=cfg.data.universe)
    if p.exists():
        base = base.model_copy(update=json.loads(p.read_text()))
    return base


def apply_settings(s: Settings) -> None:
    """Push saved settings into the in-memory config used by scans and backtests."""
    cfg = get_config()
    cfg.sizing.capital, cfg.sizing.risk_pct = s.capital, s.risk_pct
    cfg.sizing.max_position_pct = s.max_position_pct
    cfg.filters.min_price, cfg.filters.min_avg_turnover_cr = s.min_price, s.min_avg_turnover_cr
    cfg.filters.market_filter, cfg.data.universe = s.market_filter, s.universe


def live_day_update() -> None:
    """Scheduled every few minutes in market hours: refresh day trading and send alerts."""
    from backend import intraday as intra

    if intra.auto_mode() == "morning" and not JOBS.running():
        JOBS.start("intraday", lambda: {"ideas": len((intra.run("morning")["live"]
                                                     or {"ideas": []})["ideas"])})


# ------------------------------------------------------------------ app
@asynccontextmanager
async def lifespan(app: FastAPI):
    from backend.core.logging import setup_logging

    setup_logging()
    apply_settings(load_settings())
    sched = None
    cfg = get_config()
    if cfg.schedule.eod_time:
        from apscheduler.schedulers.background import BackgroundScheduler

        hh, mm = (int(x) for x in cfg.schedule.eod_time.split(":"))
        sched = BackgroundScheduler(timezone=cfg.schedule.timezone)
        sched.add_job(lambda: JOBS.running() or JOBS.start("scan", run_pipeline),
                      "cron", day_of_week="mon-fri", hour=hh, minute=mm, id="eod")
        if cfg.fno.enabled and cfg.schedule.fno_time:
            fh, fm = (int(x) for x in cfg.schedule.fno_time.split(":"))
            # longer budget overnight: that is when the 10-year history fills in
            sched.add_job(lambda: JOBS.running() or JOBS.start(
                "scan", lambda: run_pipeline(fno_minutes=45)),
                          "cron", day_of_week="tue-sat", hour=fh, minute=fm, id="fno")
        if cfg.schedule.intraday_every_min:
            sched.add_job(live_day_update, "cron", day_of_week="mon-fri", hour="9-15",
                          minute=f"*/{cfg.schedule.intraday_every_min}", id="intraday")
        sched.start()
        log.info("scheduled EOD job at %s %s", cfg.schedule.eod_time, cfg.schedule.timezone)
    if os.environ.get("AUTO_BOOTSTRAP") == "1" and not snapshot_path("summary.json").exists():
        log.info("no snapshot yet: first run downloads 10 years of prices and backtests "
                 "every strategy (roughly 15 minutes)")
        JOBS.start("scan", run_pipeline)
    yield
    if sched:
        sched.shutdown(wait=False)


app = FastAPI(title="Swing Scanner", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/summary")
def summary() -> Any:
    s = read_snapshot("summary.json")
    s["job"] = JOBS.running()
    return s


@app.get("/api/strategies")
def strategies() -> Any:
    return read_snapshot("strategies.json")


@app.get("/api/backtests/{key}")
def backtest_report(key: str) -> Any:
    return read_snapshot(f"backtests/{_safe(key)}.json")


@app.get("/api/ml")
def ml_report() -> Any:
    return read_snapshot("ml.json")


@app.get("/api/intraday")
def intraday_snapshot() -> Any:
    return read_snapshot("intraday.json")


@app.post("/api/intraday/refresh")
def intraday_refresh(mode: str = "auto") -> dict:
    """Day-trading section only (fast): evening plan, or the 09:30 morning update."""
    from backend import intraday as intra

    if mode not in ("auto", "plan", "morning"):
        raise HTTPException(422, "mode must be auto, plan or morning")
    m = intra.auto_mode() if mode == "auto" else mode

    def work() -> dict:
        out = intra.run(m)
        return {"mode": m, "watchlist": len(out["watchlist"]),
                "best": len((out["live"] or {}).get("best", []))}

    return JOBS.start("intraday", work)


@app.get("/api/fno")
def fno_watch() -> Any:
    """Squeeze watchlist and open interest table."""
    return read_snapshot("fno.json")


@app.get("/api/confirm")
def confirm_report() -> Any:
    """Share strategies with and without open interest and delivery filters."""
    return read_snapshot("confirm.json")


@app.get("/api/coverage")
def coverage() -> Any:
    """Which NSE files are loaded and which days have gaps."""
    return read_snapshot("coverage.json")


@app.post("/api/fno/update")
def fno_update(budget_min: float = 20) -> dict:
    """Fetch new NSE files and continue the history download for up to `budget_min`."""
    def work() -> dict:
        from backend.data.coverage import build_coverage
        from backend.data.fno_updater import FnoUpdater
        from backend.pipeline import write_json

        cfg, store = get_config(), PriceStore(get_engine())
        rep = FnoUpdater(store, cfg).update(budget_min=budget_min)
        write_json(snapshot_path("coverage.json"), build_coverage(store, cfg))
        return {"summary": rep.summary(), "left": rep.left, "problems": rep.problems[:20]}

    return JOBS.start("fno", work)


@app.get("/api/signals")
def signals() -> Any:
    return read_snapshot("signals.json")


@app.get("/api/picks")
def picks() -> Any:
    return read_snapshot("picks.json")


@app.get("/api/stocks")
def stocks() -> Any:
    return read_snapshot("stocks.json")


@app.get("/api/stocks/{symbol}")
def stock(symbol: str) -> Any:
    sym = _safe(symbol).upper()
    p = snapshot_path(f"stock/{sym}.json")
    if p.exists():
        return json.loads(p.read_text())
    # not in today's snapshot (no signal): build the chart from the database
    from backend.snapshot import chart_payload

    df = PriceStore(get_engine()).load(sym)
    if df.empty:
        raise HTTPException(404, f"no data for {sym}")
    rows = {r["s"]: r for r in read_snapshot("stocks.json")["rows"]}
    return {"symbol": sym, "row": rows.get(sym), "chart": chart_payload(df, 300, get_config()),
            "signals": [], "past_trades": [], "past_summary": {"trades": 0}}


@app.post("/api/scan")
def scan(update: bool = True, backtest: Literal["auto", "force", "skip"] = "auto") -> dict:
    return JOBS.start("scan", lambda: run_pipeline(update=update, backtest=backtest))


class BacktestRequest(BaseModel):
    strategy: str
    params: dict[str, Any] = Field(default_factory=dict)
    start: dt.date | None = None
    end: dt.date | None = None
    universe: str | None = None
    round_trip_cost_pct: float | None = None
    slippage_bps: float | None = None
    max_concurrent_positions: int | None = None


@app.post("/api/backtest")
def run_backtest(req: BacktestRequest) -> dict:
    from backend.strategies.registry import strategy_classes

    classes = strategy_classes()
    if req.strategy not in classes:
        raise HTTPException(404, f"unknown strategy {req.strategy}")
    try:
        strat = classes[req.strategy](req.params)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e

    if strat.market == "futures":
        # Fixed dates and sizing from config.yaml: only the rules can be varied here, and
        # every try is counted in the report
        def work_futures() -> dict:
            from backend.backtest import fno_report as fr

            cfg, store = get_config(), PriceStore(get_engine())
            strat.futures = cfg.fno.futures
            if not fr.history_complete(FnoStore(store.engine), cfg.fno.futures):
                raise RuntimeError("The futures history is not fully downloaded yet. Run "
                                   "python -m backend.data.fno_cli update first.")
            rep, _ = fr.build(strat, cfg, *fr.test_data(store, cfg))
            fr.log_settings(strat, cfg, rep)
            return {**rep, "settings_tried": fr.tried(cfg, strat.key)}

        return JOBS.start("backtest", work_futures, strategy=req.strategy)

    def work() -> dict:
        from backend.backtest.data import load_backtest_data
        from backend.backtest.report import strategy_report

        cfg = get_config().model_copy(deep=True)
        for k in ("round_trip_cost_pct", "slippage_bps", "max_concurrent_positions"):
            if getattr(req, k) is not None:
                setattr(cfg.backtest, k, getattr(req, k))
        data = load_backtest_data(PriceStore(get_engine()), cfg, req.universe)
        rep, trades = strategy_report(data, strat, cfg, req.start, req.end)
        if cfg.ml.monte_carlo and trades is not None and not trades.empty:
            from backend.backtest.montecarlo import monte_carlo

            rep["monte_carlo"] = monte_carlo(trades, cfg, pd.Timestamp(rep["start"]),
                                             pd.Timestamp(rep["end"]),
                                             runs=cfg.ml.monte_carlo_runs)
        return rep

    return JOBS.start("backtest", work, strategy=req.strategy)


@app.get("/api/jobs/{job_id}")
def job(job_id: str) -> dict:
    if job_id not in JOBS.jobs:
        raise HTTPException(404, "unknown job")
    return JOBS.jobs[job_id]


@app.get("/api/settings")
def get_settings() -> Settings:
    return load_settings()


@app.put("/api/settings")
def put_settings(s: Settings) -> Settings:
    p = get_config().path(SETTINGS_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(s.model_dump_json(indent=2))
    apply_settings(s)
    return s


class Watchlist(BaseModel):
    symbols: list[str]


def _watchlist_path() -> Path:
    return get_config().path(get_config().data.universes_dir) / "watchlist.csv"


@app.get("/api/watchlist")
def get_watchlist() -> Watchlist:
    p = _watchlist_path()
    lines = p.read_text().splitlines()[1:] if p.exists() else []
    return Watchlist(symbols=[x.split(",")[0].strip() for x in lines if x.strip()])


@app.put("/api/watchlist")
def put_watchlist(w: Watchlist) -> Watchlist:
    syms = sorted({_safe(s).upper() for s in w.symbols if s.strip()})
    _watchlist_path().write_text("Symbol\n" + "".join(f"{s}\n" for s in syms))
    return Watchlist(symbols=syms)


def _safe(s: str) -> str:
    if not s or not all(ch.isalnum() or ch in "-_&" for ch in s):
        raise HTTPException(400, "invalid name")
    return s


# ------------------------------------------------------------------ built frontend
_DIST = ROOT_DIR / "frontend" / "dist"
if _DIST.exists():
    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        root = _DIST.resolve()
        f = (root / path).resolve()
        inside = f.is_relative_to(root)
        return FileResponse(f if path and inside and f.is_file() else root / "index.html")
