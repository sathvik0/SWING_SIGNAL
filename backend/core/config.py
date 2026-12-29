"""Configuration: config.yaml (tunable defaults) + environment / .env (secrets, paths)."""

from __future__ import annotations

import datetime as dt
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class DataConfig(BaseModel):
    provider: str = "yfinance"
    history_years: int = 10
    index_symbol: str = "^NSEI"
    universe: str = "nifty500"
    universes_dir: str = "data/universes"
    csv_dir: str = "data/csv"
    requests_per_second: float = 2.0
    batch_size: int = 50
    max_retries: int = 4
    incremental_overlap_days: int = 10
    resync_tolerance_pct: float = 0.5
    inactive_after_days: int = 21


class FilterConfig(BaseModel):
    min_price: float = 50.0
    min_avg_turnover_cr: float = 5.0
    turnover_lookback: int = 20
    market_filter: bool = False


class SizingConfig(BaseModel):
    capital: float = 1_000_000
    risk_pct: float = 1.0
    max_position_pct: float = 20.0


class BacktestConfig(BaseModel):
    round_trip_cost_pct: float = 0.2
    slippage_bps: float = 5.0
    max_concurrent_positions: int = 10
    in_sample_pct: float = 70.0
    oos_degradation_flag_pct: float = 50.0
    intraday_cost_pct: float = 0.1  # round trip for day trades: brokerage, STT, charges, slippage


class HoldingConfig(BaseModel):
    """One way to manage a futures trade. Every profile is tested and reported separately."""

    name: str
    max_days: int  # out at the close of this trading day at the latest; entry day = day 1
    target_r: float | None = None
    trail: str | None = None  # "ema20" or "atr": the stop follows the price


class FuturesConfig(BaseModel):
    """How futures signals are filtered, sized and tested (backtest/futures.py)."""

    risk_pct: float = 1.0  # % of fno.backtest_capital risked per trade
    max_open_positions: int = 10
    max_exposure_x: float = 3.0  # total contract value, as a multiple of the account
    stop_atr: float = 1.5
    trail_atr: float = 3.0
    slippage_bps: float = 5.0  # per fill, rollovers included
    roll_sessions: int = 2  # move to the next month this many sessions before expiry
    min_avg_turnover_cr: float = 25.0  # shares, 20-day average
    exclude_banned: bool = True
    skip_results_days: int = 0  # skip signals this close to a results date; 0 = off
    nifty_dma: int = 0  # longs only above / shorts only below this Nifty average; 0 = off
    start: dt.date = dt.date(2017, 1, 1)
    tune_end: dt.date = dt.date(2022, 12, 31)
    validation_end: dt.date = dt.date(2024, 12, 31)  # everything later is the final test
    holding: dict[str, HoldingConfig] = Field(default_factory=lambda: {
        "short": HoldingConfig(name="Short swing", max_days=5, target_r=2.0),
        "swing": HoldingConfig(name="Swing", max_days=10, target_r=2.0),
        "positional_ema": HoldingConfig(name="Positional, 20 EMA trail", max_days=30,
                                        trail="ema20"),
        "positional_atr": HoldingConfig(name="Positional, 3x ATR trail", max_days=30,
                                        trail="atr"),
    })


class TagConfig(BaseModel):
    """Price and OI moves smaller than these are tagged neutral."""

    price_pct: float = 0.5
    oi_pct: float = 1.0


class ConfirmConfig(BaseModel):
    """Delivery filter tested on the share strategies (backtest/confirm.py)."""

    min_deliv_x: float = 1.0  # delivery % against its 20-day average; 1 = above average


class FnoConfig(BaseModel):
    """F&O, delivery and corporate-action files from NSE's archive."""

    enabled: bool = True
    history_years: float = 10
    requests_per_second: float = 3.0
    workers: int = 4
    min_members: int = 50  # fewer stocks than this in a file means it is broken
    vix_symbol: str = "^INDIAVIX"
    backtest_capital: float = 5_000_000  # ₹, futures backtests only
    tags: TagConfig = Field(default_factory=TagConfig)
    confirm: ConfirmConfig = Field(default_factory=ConfirmConfig)
    futures: FuturesConfig = Field(default_factory=FuturesConfig)


class ScheduleConfig(BaseModel):
    eod_time: str = "16:30"
    fno_time: str = "00:30"  # after midnight: NSE publishes delivery data about 23:55
    timezone: str = "Asia/Kolkata"
    intraday_every_min: int = 5  # day-trading update in market hours; 0 = off


class LLMConfig(BaseModel):
    enabled: bool = True
    model: str | None = None


class MLConfig(BaseModel):
    enabled: bool = False  # phase 2 feature flag
    monte_carlo: bool = True
    monte_carlo_runs: int = 2000


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: DataConfig = Field(default_factory=DataConfig)
    filters: FilterConfig = Field(default_factory=FilterConfig)
    sizing: SizingConfig = Field(default_factory=SizingConfig)
    backtest: BacktestConfig = Field(default_factory=BacktestConfig)
    fno: FnoConfig = Field(default_factory=FnoConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ml: MLConfig = Field(default_factory=MLConfig)
    strategies: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def path(self, relative: str) -> Path:
        """Resolve a config path relative to the repo root."""
        p = Path(relative)
        return p if p.is_absolute() else ROOT_DIR / p


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    database_url: str = ""
    log_level: str = "INFO"
    swing_config: str = ""
    anthropic_api_key: str = ""

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{ROOT_DIR / 'data' / 'swing.db'}"


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    path = Path(path) if path else Path(get_env().swing_config or ROOT_DIR / "config.yaml")
    raw: dict[str, Any] = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)


@lru_cache
def get_env() -> EnvSettings:
    return EnvSettings()


@lru_cache
def get_config() -> AppConfig:
    return load_config()
